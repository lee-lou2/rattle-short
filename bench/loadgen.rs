// Zero-dependency Rust std-only HTTP/1.1 keep-alive & pipelined load generator.
// Compiles in <0.5s with `rustc -O bench/loadgen.rs -o bench/rsloadgen` (no Cargo/crates needed).
// Verifies exact expected HTTP status on every response, records exact microsecond latency
// histograms (p50/p95/p99/p99.9), detects Date header presence, and prints one JSON object.

use std::env;
use std::fs;
use std::io::{Read, Write};
use std::net::TcpStream;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Barrier};
use std::thread;
use std::time::{Duration, Instant};

const FINE_MAX_US: usize = 20_000; // 0..20ms at 1us precision (20,000 buckets)
const COARSE_START_US: usize = 20_000;
const COARSE_STEP_US: usize = 100; // 20ms..2s at 100us precision (19,800 buckets)
const COARSE_BUCKETS: usize = 19_800;
const TOTAL_BUCKETS: usize = FINE_MAX_US + COARSE_BUCKETS + 1;

#[inline]
fn lat_to_bucket(us: u64) -> usize {
    if us < FINE_MAX_US as u64 {
        us as usize
    } else if us < (COARSE_START_US + COARSE_BUCKETS * COARSE_STEP_US) as u64 {
        FINE_MAX_US + ((us as usize - COARSE_START_US) / COARSE_STEP_US)
    } else {
        TOTAL_BUCKETS - 1
    }
}

#[inline]
fn bucket_to_ms(b: usize) -> f64 {
    if b < FINE_MAX_US {
        b as f64 / 1000.0
    } else if b < FINE_MAX_US + COARSE_BUCKETS {
        (COARSE_START_US + (b - FINE_MAX_US) * COARSE_STEP_US) as f64 / 1000.0
    } else {
        (COARSE_START_US + COARSE_BUCKETS * COARSE_STEP_US) as f64 / 1000.0
    }
}

#[derive(Clone, Copy)]
enum Mode {
    ZipfGet,
    UniformGet,
    SeqGet,
    PostNew,
    PostDup,
}

#[derive(Clone)]
struct Config {
    addr: String,
    host_hdr: String,
    mode: Mode,
    keys: Arc<Vec<String>>,
    dup_body: Arc<String>,
    expect_status: u16,
    expect_alt_status: Option<u16>,
    concurrency: usize,
    threads: usize,
    duration_s: f64,
    pipeline: usize,
    zipf_alpha: f64,
    run_tag: u64,
}

struct WorkerStats {
    requests: u64,
    ok_requests: u64,
    errors: u64,
    bytes_read: u64,
    date_header_seen: bool,
    hist: Vec<u64>,
}

impl WorkerStats {
    fn new() -> Self {
        Self {
            requests: 0,
            ok_requests: 0,
            errors: 0,
            bytes_read: 0,
            date_header_seen: false,
            hist: vec![0u64; TOTAL_BUCKETS],
        }
    }

    fn merge(&mut self, other: &WorkerStats) {
        self.requests += other.requests;
        self.ok_requests += other.ok_requests;
        self.errors += other.errors;
        self.bytes_read += other.bytes_read;
        self.date_header_seen |= other.date_header_seen;
        for i in 0..TOTAL_BUCKETS {
            self.hist[i] += other.hist[i];
        }
    }
}

#[inline]
fn xorshift64(state: &mut u64) -> u64 {
    let mut x = *state;
    x ^= x << 13;
    x ^= x >> 7;
    x ^= x << 17;
    *state = x;
    x
}

fn build_zipf_cdf(n: usize, alpha: f64) -> Vec<f64> {
    let limit = n.min(10_000);
    let mut cdf = Vec::with_capacity(limit);
    let mut acc = 0.0;
    for i in 1..=limit {
        acc += 1.0 / (i as f64).powf(alpha);
        cdf.push(acc);
    }
    for v in &mut cdf {
        *v /= acc;
    }
    cdf
}

#[inline]
fn sample_zipf(cdf: &[f64], rng: &mut u64) -> usize {
    let u = (xorshift64(rng) as f64) / (u64::MAX as f64);
    match cdf.binary_search_by(|p| p.partial_cmp(&u).unwrap_or(std::cmp::Ordering::Equal)) {
        Ok(idx) => idx,
        Err(idx) => idx.min(cdf.len() - 1),
    }
}

fn find_header_end(buf: &[u8]) -> Option<usize> {
    if buf.len() < 4 {
        return None;
    }
    for i in 0..=(buf.len() - 4) {
        if buf[i] == b'\r' && buf[i + 1] == b'\n' && buf[i + 2] == b'\r' && buf[i + 3] == b'\n' {
            return Some(i + 4);
        }
    }
    None
}

fn parse_status_and_cl(hdr: &[u8]) -> Option<(u16, usize, bool)> {
    // Expect "HTTP/1.x DDD"
    if hdr.len() < 12 || !hdr.starts_with(b"HTTP/1.") {
        return None;
    }
    let s0 = (hdr[9] as u16).checked_sub(b'0' as u16)?;
    let s1 = (hdr[10] as u16).checked_sub(b'0' as u16)?;
    let s2 = (hdr[11] as u16).checked_sub(b'0' as u16)?;
    if s0 > 9 || s1 > 9 || s2 > 9 {
        return None;
    }
    let status = s0 * 100 + s1 * 10 + s2;
    let mut cl: usize = 0;
    let mut has_date = false;
    let mut is_chunked = false;
    for line in hdr.split(|&b| b == b'\n') {
        let line = line.strip_suffix(b"\r").unwrap_or(line);
        if line.len() >= 15 && line[..15].eq_ignore_ascii_case(b"content-length:") {
            let val = std::str::from_utf8(&line[15..]).ok()?.trim();
            cl = val.parse::<usize>().ok()?;
        } else if line.len() >= 18 && line[..18].eq_ignore_ascii_case(b"transfer-encoding:") {
            let val = std::str::from_utf8(&line[18..]).ok()?.to_ascii_lowercase();
            if val.contains("chunked") {
                is_chunked = true;
            }
        } else if line.len() >= 5 && line[..5].eq_ignore_ascii_case(b"date:") {
            has_date = true;
        }
    }
    if is_chunked {
        return None;
    }
    // RFC 9112 §6.3: 1xx, 204, and 304 responses carry no message body.
    if (100..200).contains(&status) || status == 204 || status == 304 {
        cl = 0;
    }
    Some((status, cl, has_date))
}

fn read_n_responses(
    stream: &mut TcpStream,
    buf: &mut Vec<u8>,
    count: usize,
    expect_a: u16,
    expect_b: Option<u16>,
    stats: &mut WorkerStats,
) -> Result<(), ()> {
    let mut consumed = 0usize;
    let mut done = 0usize;
    let mut scratch = [0u8; 8192];

    while done < count {
        while done < count {
            let view = &buf[consumed..];
            let Some(hdr_end) = find_header_end(view) else {
                break;
            };
            let Some((status, cl, has_date)) = parse_status_and_cl(&view[..hdr_end]) else {
                return Err(());
            };
            let total = hdr_end + cl;
            if view.len() < total {
                break;
            }
            stats.requests += 1;
            stats.bytes_read += total as u64;
            if has_date {
                stats.date_header_seen = true;
            }
            if status == expect_a || expect_b == Some(status) {
                stats.ok_requests += 1;
            } else {
                stats.errors += 1;
            }
            consumed += total;
            done += 1;
        }
        if done < count {
            if consumed > 0 {
                buf.drain(..consumed);
                consumed = 0;
            }
            let n = stream.read(&mut scratch).map_err(|_| ())?;
            if n == 0 {
                return Err(());
            }
            buf.extend_from_slice(&scratch[..n]);
        }
    }
    if consumed > 0 {
        buf.drain(..consumed);
    }
    Ok(())
}

fn percentile_ms(hist: &[u64], total: u64, p: f64) -> f64 {
    if total == 0 {
        return 0.0;
    }
    let target = ((total as f64) * p).ceil() as u64;
    let mut acc = 0u64;
    for (b, &cnt) in hist.iter().enumerate() {
        acc += cnt;
        if acc >= target {
            return bucket_to_ms(b);
        }
    }
    bucket_to_ms(TOTAL_BUCKETS - 1)
}

fn format_request(cfg: &Config, mode: Mode, key_idx: usize, unique_id: u64, out: &mut Vec<u8>) {
    match mode {
        Mode::ZipfGet | Mode::UniformGet | Mode::SeqGet => {
            let key = &cfg.keys[key_idx % cfg.keys.len()];
            out.extend_from_slice(b"GET /");
            out.extend_from_slice(key.as_bytes());
            out.extend_from_slice(b" HTTP/1.1\r\nHost: ");
            out.extend_from_slice(cfg.host_hdr.as_bytes());
            out.extend_from_slice(b"\r\nConnection: keep-alive\r\n\r\n");
        }
        Mode::PostDup => {
            let body = cfg.dup_body.as_bytes();
            let _ = write!(
                out,
                "POST /v1/urls HTTP/1.1\r\nHost: {}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: keep-alive\r\n\r\n",
                cfg.host_hdr,
                body.len()
            );
            out.extend_from_slice(body);
        }
        Mode::PostNew => {
            let body = format!(
                "{{\"defaultFallbackUrl\":\"https://bench.example.com/n/{}/{}\"}}",
                cfg.run_tag, unique_id
            );
            let _ = write!(
                out,
                "POST /v1/urls HTTP/1.1\r\nHost: {}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: keep-alive\r\n\r\n{}",
                cfg.host_hdr,
                body.len(),
                body
            );
        }
    }
}

fn run_conn_group(cfg: Config, stop: Arc<AtomicBool>, barrier: Arc<Barrier>, group_id: usize, conns: usize, cdf: Arc<Vec<f64>>) -> WorkerStats {
    let mut stats = WorkerStats::new();
    let mut rng = 0x9e37_79b9_7f4a_7c15u64 ^ ((group_id as u64 + 1) * 0xbf58_476d_1ce4_e5b9);
    let mut seq = (group_id as u64) * 1_000_000;
    let mut req_buf = Vec::with_capacity(cfg.pipeline * 256);
    let mut rx_buf = Vec::with_capacity(16_384);

    // Simple multi-connection round-robin inside one OS thread keeps syscall load balanced cleanly
    // when concurrency > threads (for high RPS single-thread vs multi-thread clients).
    let mut streams: Vec<TcpStream> = Vec::with_capacity(conns);
    for _ in 0..conns {
        if let Ok(s) = TcpStream::connect(&cfg.addr) {
            let _ = s.set_nodelay(true);
            let _ = s.set_read_timeout(Some(Duration::from_secs(5)));
            let _ = s.set_write_timeout(Some(Duration::from_secs(5)));
            streams.push(s);
        } else {
            stats.requests += 1;
            stats.errors += 1;
        }
    }
    barrier.wait();
    if streams.is_empty() {
        return stats;
    }

    let mut conn_idx = 0usize;
    let mut cold_stride = group_id;
    let key_len = cfg.keys.len();

    let n_streams = streams.len();
    while !stop.load(Ordering::Relaxed) {
        let s = &mut streams[conn_idx];
        conn_idx = (conn_idx + 1) % n_streams;

        req_buf.clear();
        for _ in 0..cfg.pipeline {
            let key_idx = match cfg.mode {
                Mode::ZipfGet => sample_zipf(&cdf, &mut rng),
                Mode::UniformGet => (xorshift64(&mut rng) as usize) % key_len,
                Mode::SeqGet => {
                    let k = cold_stride % key_len;
                    cold_stride = cold_stride.wrapping_add(cfg.threads.max(1));
                    k
                }
                Mode::PostNew | Mode::PostDup => 0,
            };
            seq += 1;
            format_request(&cfg, cfg.mode, key_idx, seq, &mut req_buf);
        }

        let t0 = Instant::now();
        if s.write_all(&req_buf).is_err() {
            stats.requests += cfg.pipeline as u64;
            stats.errors += cfg.pipeline as u64;
            if let Ok(ns) = TcpStream::connect(&cfg.addr) {
                let _ = ns.set_nodelay(true);
                let _ = ns.set_read_timeout(Some(Duration::from_secs(5)));
                let _ = ns.set_write_timeout(Some(Duration::from_secs(5)));
                *s = ns;
            }
            rx_buf.clear();
            continue;
        }
        let req_before = stats.requests;
        let ok = read_n_responses(
            s,
            &mut rx_buf,
            cfg.pipeline,
            cfg.expect_status,
            cfg.expect_alt_status,
            &mut stats,
        );
        let dt_us = t0.elapsed().as_micros() as u64;
        if ok.is_ok() {
            // Record conservative full-batch RTT per pipelined response (upper bound vs dt_us / pipeline).
            let b = lat_to_bucket(dt_us);
            stats.hist[b] += cfg.pipeline as u64;
        } else {
            // Count only the remaining unread responses in the batch so requests == ok_requests + errors.
            let done_in_batch = stats.requests.saturating_sub(req_before);
            let remaining = (cfg.pipeline as u64).saturating_sub(done_in_batch);
            stats.requests += remaining;
            stats.errors += remaining;
            rx_buf.clear();
            if let Ok(ns) = TcpStream::connect(&cfg.addr) {
                let _ = ns.set_nodelay(true);
                let _ = ns.set_read_timeout(Some(Duration::from_secs(5)));
                let _ = ns.set_write_timeout(Some(Duration::from_secs(5)));
                *s = ns;
            }
        }
    }
    stats
}

fn parse_args() -> Config {
    let mut addr = "127.0.0.1:3000".to_string();
    let mut mode_s = "zipf".to_string();
    let mut keys_file = String::new();
    let mut dup_file = String::new();
    let mut expect_status = 302u16;
    let mut expect_alt_status = None;
    let mut concurrency = 64usize;
    let mut threads = 4usize;
    let mut duration_s = 15.0f64;
    let mut pipeline = 1usize;
    let mut zipf_alpha = 1.1f64;
    let mut run_tag = 1u64;

    let args: Vec<String> = env::args().collect();
    let mut i = 1;
    while i < args.len() {
        let next = |idx: &mut usize| -> String {
            *idx += 1;
            args.get(*idx).cloned().unwrap_or_default()
        };
        match args[i].as_str() {
            "--addr" => addr = next(&mut i),
            "--mode" => mode_s = next(&mut i),
            "--keys" => keys_file = next(&mut i),
            "--dup-body-file" => dup_file = next(&mut i),
            "--expect" => expect_status = next(&mut i).parse().expect("bad --expect"),
            "--expect-alt" => expect_alt_status = Some(next(&mut i).parse().expect("bad --expect-alt")),
            "--concurrency" => concurrency = next(&mut i).parse().expect("bad --concurrency"),
            "--threads" => threads = next(&mut i).parse().expect("bad --threads"),
            "--duration" => duration_s = next(&mut i).parse().expect("bad --duration"),
            "--pipeline" => pipeline = next(&mut i).parse().expect("bad --pipeline"),
            "--zipf-alpha" => zipf_alpha = next(&mut i).parse().expect("bad --zipf-alpha"),
            "--run-tag" => run_tag = next(&mut i).parse().expect("bad --run-tag"),
            other => {
                eprintln!("unknown arg: {other}");
                std::process::exit(2);
            }
        }
        i += 1;
    }

    let mode = match mode_s.as_str() {
        "zipf" => Mode::ZipfGet,
        "uniform" => Mode::UniformGet,
        "seq" => Mode::SeqGet,
        "post_new" => Mode::PostNew,
        "post_dup" => Mode::PostDup,
        other => {
            eprintln!("unknown --mode: {other}");
            std::process::exit(2);
        }
    };

    let keys: Vec<String> = if !keys_file.is_empty() {
        fs::read_to_string(&keys_file)
            .expect("read keys file")
            .lines()
            .filter(|l| !l.is_empty())
            .map(str::to_string)
            .collect()
    } else {
        vec!["A1Z".to_string()]
    };
    let dup_body = if !dup_file.is_empty() {
        fs::read_to_string(&dup_file).expect("read dup body file").trim().to_string()
    } else {
        "{\"defaultFallbackUrl\":\"https://example.com/item/1\"}".to_string()
    };

    let host_hdr = addr.clone();
    Config {
        addr,
        host_hdr,
        mode,
        keys: Arc::new(keys),
        dup_body: Arc::new(dup_body),
        expect_status,
        expect_alt_status,
        concurrency: concurrency.max(1),
        threads: threads.max(1).min(concurrency.max(1)),
        duration_s: duration_s.max(0.5),
        pipeline: pipeline.max(1),
        zipf_alpha,
        run_tag,
    }
}

fn main() {
    let cfg = parse_args();
    // Spawn 1 thread per connection when concurrency <= 128 (maximizes async overlap with blocking std TcpStream),
    // otherwise distribute connections across `threads` OS threads.
    let worker_threads = if cfg.concurrency <= 128 {
        cfg.concurrency
    } else {
        cfg.threads
    };
    let cdf = Arc::new(build_zipf_cdf(cfg.keys.len(), cfg.zipf_alpha));
    let stop = Arc::new(AtomicBool::new(false));
    let mut handles = Vec::with_capacity(worker_threads);
    let base_conns = cfg.concurrency / worker_threads;
    let rem = cfg.concurrency % worker_threads;

    let spawned = (0..worker_threads)
        .filter(|&tid| base_conns + usize::from(tid < rem) > 0)
        .count();
    let barrier = Arc::new(Barrier::new(spawned + 1));

    for tid in 0..worker_threads {
        let conns = base_conns + usize::from(tid < rem);
        if conns == 0 {
            continue;
        }
        let cfg_c = cfg.clone();
        let stop_c = stop.clone();
        let barrier_c = barrier.clone();
        let cdf_c = cdf.clone();
        handles.push(thread::spawn(move || run_conn_group(cfg_c, stop_c, barrier_c, tid, conns, cdf_c)));
    }

    barrier.wait();
    let t_start = Instant::now();
    thread::sleep(Duration::from_secs_f64(cfg.duration_s));
    stop.store(true, Ordering::Relaxed);

    let mut total = WorkerStats::new();
    for h in handles {
        total.merge(&h.join().expect("worker join"));
    }
    let elapsed = t_start.elapsed().as_secs_f64();
    let rps = total.ok_requests as f64 / elapsed;
    let mb_s = (total.bytes_read as f64 / (1024.0 * 1024.0)) / elapsed;
    let avg_resp_bytes = if total.requests > 0 {
        total.bytes_read as f64 / total.requests as f64
    } else {
        0.0
    };
    let p50 = percentile_ms(&total.hist, total.ok_requests, 0.50);
    let p95 = percentile_ms(&total.hist, total.ok_requests, 0.95);
    let p99 = percentile_ms(&total.hist, total.ok_requests, 0.99);
    let p999 = percentile_ms(&total.hist, total.ok_requests, 0.999);

    println!(
        "{{\"elapsed_s\":{elapsed:.4},\"requests\":{},\"ok_requests\":{},\"errors\":{},\"rps\":{rps:.2},\"transfer_mb_s\":{mb_s:.3},\"avg_response_bytes\":{avg_resp_bytes:.1},\"date_header_seen\":{},\"latency_ms\":{{\"p50\":{p50:.3},\"p95\":{p95:.3},\"p99\":{p99:.3},\"p999\":{p999:.3}}}}}",
        total.requests,
        total.ok_requests,
        total.errors,
        total.date_header_seen
    );
}
