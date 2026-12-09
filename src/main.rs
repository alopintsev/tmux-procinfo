#[cfg(not(target_os = "linux"))]
compile_error!("tmux-procinfo currently supports Linux only");

use std::env;
use std::ffi::OsString;
use std::fs;
use std::io;
use std::os::unix::fs::{FileTypeExt, MetadataExt};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{self, Command};

const USAGE: &str =
    "Usage: tmux-procinfo --tty /dev/pts/N [--pane-pid PID] [--socket PATH --client CLIENT] [--duration MS]\n\
Print foreground process status, or display it in a tmux client.\n\
Duration: 1..60000 milliseconds (default: 3000).";

struct Options {
    tty: PathBuf,
    pane_pid: Option<u32>,
    socket: Option<OsString>,
    client: Option<OsString>,
    duration: u32,
}

#[derive(Debug)]
struct Process {
    pid: u32,
    name: String,
    state: char,
    group: i64,
    session: i64,
    tty: i32,
    foreground: i64,
    user_ticks: u64,
    system_ticks: u64,
    start_ticks: u64,
    rss_pages: u64,
}

fn options(args: impl Iterator<Item = OsString>) -> Result<Option<Options>, String> {
    let mut args = args;
    let mut tty = None;
    let mut pane_pid = None;
    let mut socket = None;
    let mut client = None;
    let mut duration = 3000;
    while let Some(flag) = args.next() {
        if flag == "--help" || flag == "-h" {
            return Ok(None);
        }
        if !matches!(
            flag.to_str(),
            Some("--tty" | "--pane-pid" | "--socket" | "--client" | "--duration")
        ) {
            return Err(format!("unknown option: {}", flag.to_string_lossy()));
        }
        let value = args
            .next()
            .ok_or_else(|| format!("missing value for {}", flag.to_string_lossy()))?;
        if value.is_empty() {
            return Err(format!("empty value for {}", flag.to_string_lossy()));
        }
        match flag.to_str() {
            Some("--tty") => tty = Some(PathBuf::from(value)),
            Some("--pane-pid") => {
                let text = value.to_str().ok_or("invalid pane PID")?;
                let pid = text.parse::<u32>().map_err(|_| "invalid pane PID")?;
                if !text.bytes().all(|ch| ch.is_ascii_digit()) || pid == 0 || pid > i32::MAX as u32
                {
                    return Err("pane PID must be a positive process ID".into());
                }
                pane_pid = Some(pid);
            }
            Some("--socket") => socket = Some(value),
            Some("--client") => client = Some(value),
            Some("--duration") => {
                let text = value.to_str().ok_or("invalid duration")?;
                if !text.bytes().all(|ch| ch.is_ascii_digit()) {
                    return Err("duration must be an integer from 1 to 60000".into());
                }
                duration = text.parse::<u32>().map_err(|_| "invalid duration")?;
                if !(1..=60000).contains(&duration) {
                    return Err("duration must be from 1 to 60000".into());
                }
            }
            _ => unreachable!(),
        }
    }
    if socket.is_some() != client.is_some() {
        return Err("--socket and --client must be supplied together".into());
    }
    Ok(Some(Options {
        tty: tty.ok_or("--tty is required")?,
        pane_pid,
        socket,
        client,
        duration,
    }))
}

// The parenthesized comm field may itself contain spaces, newlines and ')'.
fn parse_stat(raw: &str) -> Option<Process> {
    let open = raw.find('(')?;
    let close = raw.rfind(')')?;
    if close <= open {
        return None;
    }
    let fields: Vec<_> = raw[close + 1..].split_whitespace().collect();
    if fields.len() < 22 {
        return None;
    }
    Some(Process {
        pid: raw[..open].trim().parse().ok()?,
        name: raw[open + 1..close].to_owned(),
        state: fields[0].chars().next()?,
        group: fields[2].parse().ok()?,
        session: fields[3].parse().ok()?,
        tty: fields[4].parse().ok()?,
        foreground: fields[5].parse().ok()?,
        user_ticks: fields[11].parse().ok()?,
        system_ticks: fields[12].parse().ok()?,
        start_ticks: fields[19].parse().ok()?,
        rss_pages: fields[21].parse::<i64>().ok()?.max(0) as u64,
    })
}

fn same_tty(number: i32, device: u64) -> bool {
    // procfs stores the Linux new_encode_dev() value as a signed 32-bit int.
    let encoded = u64::from(number as u32);
    let major = (encoded >> 8) & 0xfff;
    let minor = (encoded & 0xff) | ((encoded >> 12) & 0xfff00);
    let device_major = ((device >> 8) & 0xfff) | ((device >> 32) & 0xfffff000);
    let device_minor = (device & 0xff) | ((device >> 12) & 0xffffff00);
    number != 0 && major == device_major && minor == device_minor
}

fn is_foreground(candidate: &Process, device: u64, session: Option<i64>) -> bool {
    candidate.group > 0
        && candidate.group == candidate.foreground
        && !matches!(candidate.state, 'Z' | 'X')
        && same_tty(candidate.tty, device)
        && session.is_none_or(|session| session == candidate.session)
}

fn foreground_process(device: u64, session: Option<i64>) -> io::Result<Option<Process>> {
    let mut selected: Option<Process> = None;
    for entry in fs::read_dir("/proc")?.flatten() {
        if entry
            .file_name()
            .to_str()
            .and_then(|name| name.parse::<u32>().ok())
            .is_none()
        {
            continue;
        }
        let Ok(raw) = fs::read(entry.path().join("stat")) else {
            continue;
        };
        let Some(candidate) = parse_stat(&String::from_utf8_lossy(&raw)) else {
            continue;
        };
        if !is_foreground(&candidate, device, session) {
            continue;
        }
        if selected
            .as_ref()
            .is_none_or(|current| candidate.pid < current.pid)
        {
            selected = Some(candidate);
        }
    }
    Ok(selected)
}

fn clock_parameters(auxv: &[u8]) -> Option<(f64, u64)> {
    const WORD: usize = size_of::<usize>();
    let mut ticks = None;
    let mut page_size = None;
    for pair in auxv.chunks_exact(2 * WORD) {
        let key = usize::from_ne_bytes(pair[..WORD].try_into().ok()?);
        let value = usize::from_ne_bytes(pair[WORD..].try_into().ok()?);
        match key {
            0 => break,
            6 => page_size = Some(value as u64), // AT_PAGESZ
            17 => ticks = Some(value as f64),    // AT_CLKTCK
            _ => (),
        }
    }
    match (ticks, page_size) {
        (Some(ticks), Some(page)) if ticks > 0.0 && page > 0 => Some((ticks, page)),
        _ => None,
    }
}

fn clean_text(text: &str) -> String {
    text.chars()
        .map(|ch| if ch.is_control() { '?' } else { ch })
        .collect()
}

fn state_name(state: char) -> &'static str {
    match state {
        'R' => "running/runnable",
        'S' => "sleeping",
        'D' => "uninterruptible",
        'T' => "stopped",
        't' => "tracing stop",
        'I' => "idle",
        _ => "unknown",
    }
}

fn format_status(
    p: &Process,
    load: f64,
    uptime: f64,
    ticks: f64,
    page: u64,
    channel: &str,
) -> String {
    let user = p.user_ticks as f64 / ticks;
    let system = p.system_ticks as f64 / ticks;
    let elapsed = (uptime - p.start_ticks as f64 / ticks).max(0.0);
    let cpu = if elapsed >= 1.0 / ticks {
        100.0 * (user + system) / elapsed
    } else {
        0.0
    };
    let rss = p.rss_pages.saturating_mul(page) / 1024;
    let mut state = state_name(p.state).to_owned();
    if matches!(p.state, 'S' | 'D') && !channel.is_empty() && channel != "0" {
        state.push('/');
        state.push_str(&clean_text(channel));
    }
    format!("load: {load:.2}  cmd: {} {} [{state}] {elapsed:.2}r {user:.2}u {system:.2}s {cpu:.0}% {rss}k",
        clean_text(&p.name), p.pid)
}

fn first_number(path: &str) -> io::Result<f64> {
    fs::read_to_string(path)?
        .split_whitespace()
        .next()
        .and_then(|value| value.parse::<f64>().ok())
        .filter(|value| value.is_finite() && *value >= 0.0)
        .ok_or_else(|| {
            io::Error::new(
                io::ErrorKind::InvalidData,
                format!("invalid data in {path}"),
            )
        })
}

fn snapshot(tty: &Path, pane_pid: Option<u32>) -> io::Result<String> {
    let metadata = fs::metadata(tty)?;
    if !metadata.file_type().is_char_device() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "--tty must name a terminal character device",
        ));
    }
    // Different devpts mounts can reuse device numbers with shared PID visibility.
    // tmux's initial pane process identifies the intended terminal session.
    let session = if let Some(pid) = pane_pid {
        let raw = fs::read(format!("/proc/{pid}/stat"))?;
        let pane = parse_stat(&String::from_utf8_lossy(&raw)).ok_or_else(|| {
            io::Error::new(io::ErrorKind::InvalidData, "invalid pane process stat")
        })?;
        Some(pane.session)
    } else {
        None
    };
    let Some(process) = foreground_process(metadata.rdev(), session)? else {
        return Ok("No visible foreground process (unavailable).".into());
    };
    let (ticks, page) = clock_parameters(&fs::read("/proc/self/auxv")?).ok_or_else(|| {
        io::Error::new(
            io::ErrorKind::InvalidData,
            "missing Linux clock/page parameters",
        )
    })?;
    let channel = fs::read_to_string(format!("/proc/{}/wchan", process.pid)).unwrap_or_default();
    Ok(format_status(
        &process,
        first_number("/proc/loadavg")?,
        first_number("/proc/uptime")?,
        ticks,
        page,
        channel.trim(),
    ))
}

fn escape_tmux(text: &str) -> String {
    // tmux 3.3a has no display-message -l. Protect both formats/styles and strftime.
    text.replace('#', "##").replace('%', "%%")
}

fn run(opts: Options) -> Result<(), String> {
    let status = snapshot(&opts.tty, opts.pane_pid)
        .map_err(|error| format!("{}: {error}", opts.tty.display()))?;
    if let (Some(socket), Some(client)) = (opts.socket, opts.client) {
        // Replace the helper with the tmux client: no additional child processes.
        let error = Command::new("tmux")
            .arg("-S")
            .arg(socket)
            .args(["display-message", "-c"])
            .arg(client)
            .args(["-d", &opts.duration.to_string(), "--"])
            .arg(escape_tmux(&status))
            .exec();
        Err(format!("could not execute tmux: {error}"))
    } else {
        println!("{status}");
        Ok(())
    }
}

fn main() {
    let result = match options(env::args_os().skip(1)) {
        Ok(Some(opts)) => run(opts),
        Ok(None) => {
            println!("{USAGE}");
            Ok(())
        }
        Err(error) => Err(format!("{error}\n{USAGE}")),
    };
    if let Err(error) = result {
        eprintln!("tmux-procinfo: {error}");
        process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn stat(name: &str) -> String {
        format!("42 ({name}) S 1 42 42 34816 42 0 0 0 0 0 25 5 0 0 20 0 1 0 1000 4096 12 0")
    }

    #[test]
    fn parses_names_with_spaces_parentheses_and_newlines() {
        let p = parse_stat(&stat("odd ) name(\n")).unwrap();
        assert_eq!(p.name, "odd ) name(\n");
        assert_eq!(
            (
                p.pid,
                p.user_ticks,
                p.system_ticks,
                p.start_ticks,
                p.rss_pages
            ),
            (42, 25, 5, 1000, 12)
        );
    }

    #[test]
    fn rejects_incomplete_and_invalid_stats() {
        for raw in ["", "42 (x)", "42 (x) R 1", "x (x) R", "42 (x) R 1 nope"] {
            assert!(parse_stat(raw).is_none());
        }
    }

    #[test]
    fn matches_tty_with_high_minor_and_signed_encoding() {
        for minor in [0_u64, 255, 256, 4096, 0xfffff] {
            let encoded = (136 << 8) | (minor & 0xff) | ((minor & !0xff) << 12);
            assert!(same_tty(encoded as i32, encoded));
            assert!(!same_tty(encoded as i32, 137 << 8));
        }
        assert!(!same_tty(0, 0));
    }

    #[test]
    fn session_anchor_disambiguates_reused_tty_device_numbers() {
        let candidate = parse_stat(&stat("sleep")).unwrap();
        assert!(is_foreground(&candidate, 34816, Some(42)));
        assert!(!is_foreground(&candidate, 34816, Some(7)));
    }

    #[test]
    fn reads_native_auxiliary_vector_without_libc_calls() {
        let values = [6_usize, 4096, 17, 100, 0, 0];
        let bytes: Vec<_> = values.into_iter().flat_map(usize::to_ne_bytes).collect();
        assert_eq!(clock_parameters(&bytes), Some((100.0, 4096)));
        assert_eq!(clock_parameters(&[]), None);
    }

    #[test]
    fn formats_cpu_seconds_rss_and_literal_names() {
        let p = parse_stat(&stat("%H#{host})")).unwrap();
        assert_eq!(
            format_status(&p, 1.25, 12.0, 100.0, 4096, "wait"),
            "load: 1.25  cmd: %H#{host}) 42 [sleeping/wait] 2.00r 0.25u 0.05s 15% 48k"
        );
        assert_eq!(clean_text("x\n\x1b\0"), "x???");
        assert_eq!(escape_tmux("%H#{host}#[red]"), "%%H##{host}##[red]");
    }

    #[test]
    fn validates_cli_destination_and_duration() {
        let parse = |args: &[&str]| options(args.iter().map(OsString::from));
        assert!(parse(&["--help"]).unwrap().is_none());
        assert!(parse(&["--tty", "/dev/pts/1"]).is_ok());
        assert!(parse(&["--tty", "/dev/pts/1", "--socket", "/tmp/s"]).is_err());
        for duration in ["0", "60001", "-1", "+1", "1.5", "999999999999999999999"] {
            assert!(parse(&["--tty", "/dev/pts/1", "--duration", duration]).is_err());
        }
    }
}
