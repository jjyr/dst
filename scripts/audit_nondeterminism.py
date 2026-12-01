#!/usr/bin/env python3
"""Zero-intrusion polyglot scanner for nondeterminism leaks and dual-write crash windows.

Supports Rust, Go, TypeScript/JavaScript, Python, C/C++, Java, Kotlin, Scala, C#, Zig,
Swift, Ruby, Elixir, and PHP using only the Python standard library.
Masks comments and string literals before rule matching to minimize false positives.
Never writes files inside the target repository.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Iterable

LANG_EXTENSIONS: dict[str, str] = {
    ".rs": "rust",
    ".go": "go",
    ".ts": "ts",
    ".tsx": "ts",
    ".mts": "ts",
    ".cts": "ts",
    ".js": "ts",
    ".jsx": "ts",
    ".mjs": "ts",
    ".cjs": "ts",
    ".py": "python",
    ".c": "cpp",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".h": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".java": "java",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".scala": "scala",
    ".cs": "csharp",
    ".zig": "zig",
    ".swift": "swift",
    ".rb": "ruby",
    ".ex": "elixir",
    ".exs": "elixir",
    ".php": "php",
}

ALL_LANGUAGES = tuple(sorted(set(LANG_EXTENSIONS.values())))

HASH_COMMENT_LANGS = {"python", "ruby", "elixir"}
NESTED_BLOCK_COMMENT_LANGS = {"rust", "kotlin", "scala", "swift"}
RUST_RAW_STRING_RE = re.compile(r'(?:br|r)(#{0,16})"')
RUST_LIFETIME_RE = re.compile(r"'[A-Za-z_][A-Za-z0-9_]*")

SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".local",
    ".next",
    ".nuxt",
    ".venv",
    "venv",
    "node_modules",
    "target",
    "dist",
    "build",
    "out",
    "bin",
    "obj",
    "zig-out",
    ".zig-cache",
    "_build",
    "deps",
    "vendor",
    "third_party",
    "third-party",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".gradle",
    "coverage",
    "website",
    "docs",
    "examples",
}

TEST_DIR_NAMES = {"tests", "test", "spec", "__tests__", "testdata", "fixtures", "benches", "sim"}

TEST_FILE_PATTERNS = (
    re.compile(r"(?:^|/)test_[^/]+\.(?:py|c|cc|cpp|cxx|zig|rb)$", re.I),
    re.compile(r"(?:^|/)[^/]+_test\.(?:go|rs|py|ts|js|c|cc|cpp|cxx|zig|rb|exs|php)$", re.I),
    re.compile(r"(?:^|/)[^/]+_spec\.rb$", re.I),
    re.compile(r"(?:^|/)[^/]+\.(?:test|spec)\.[cm]?[jt]sx?$", re.I),
    re.compile(r"(?:^|/)tests?\.rs$", re.I),
    re.compile(r"(?:^|/)(?:Test[^/]+|[^/]+(?:Tests?|IT|Spec|Suite))\.(?:java|kt|kts|scala|cs|swift|php)$"),
)


@dataclass(frozen=True)
class Rule:
    language: str
    category: str
    rule_id: str
    pattern: re.Pattern[str]
    message: str


def _c(expr: str) -> re.Pattern[str]:
    return re.compile(expr)


RULES: tuple[Rule, ...] = (
    # --- Rust ---
    Rule("rust", "wall_clock", "rust.system_time", _c(r"\b(?:std::time::)?SystemTime::now\s*\("), "Direct wall-clock read; inject a Clock trait"),
    Rule("rust", "wall_clock", "rust.instant_now", _c(r"(?<!tokio::time::)\b(?:std::time::)?Instant::now\s*\("), "Direct OS monotonic clock read; use virtual clock or tokio::time::Instant"),
    Rule("rust", "wall_clock", "rust.chrono_now", _c(r"\b(?:Utc|Local)::now\s*\("), "Direct chrono wall-clock read; inject Clock"),
    Rule("rust", "wall_clock", "rust.thread_sleep", _c(r"\b(?:std::)?thread::sleep\s*\("), "Blocking OS thread sleep bypasses virtual time"),
    Rule("rust", "rng_and_order", "rust.os_rng", _c(r"\b(?:OsRng|thread_rng\s*\(|rand::random\b|rand::rng\s*\()"), "Unseeded host entropy; derive from injected IdGen/Rng"),
    Rule("rust", "rng_and_order", "rust.uuid_v4", _c(r"\bUuid::new_v4\s*\("), "Random UUID leaks host entropy; inject IdGen"),
    Rule("rust", "rng_and_order", "rust.hashmap_new", _c(r"\bHashMap::(?:new|with_capacity)\s*\("), "Randomized HashMap iteration order can break determinism if iterated for output/scheduling"),
    Rule("rust", "external_io", "rust.process_command", _c(r"\b(?:std::process::|tokio::process::)?Command::new\s*\("), "Direct OS subprocess spawn; route through fail-closed CommandRunner"),
    Rule("rust", "external_io", "rust.raw_tcp", _c(r"\b(?:std::net|tokio::net)::(?:TcpStream|TcpListener|UdpSocket)::(?:connect|bind)\s*\("), "Direct OS socket call; inject transport connector/listener seam"),
    Rule("rust", "global_state", "rust.global_mutable", _c(r"\bstatic\s+(?:mut\b|[A-Z0-9_]+\s*:\s*(?:OnceLock|LazyLock|Lazy|Mutex|RwLock|Atomic))"), "Process-global mutable state breaks parallel/isolated simulation worlds"),
    Rule("rust", "background_thread", "rust.thread_spawn", _c(r"\b(?:std::)?thread::(?:spawn|Builder::new)\b"), "Uncontrolled OS background thread races virtual time"),
    # --- Go ---
    Rule("go", "wall_clock", "go.time_now", _c(r"\btime\.(?:Now|Since|Until)\s*\("), "Direct wall-clock read; inject Clock interface"),
    Rule("go", "wall_clock", "go.time_sleep", _c(r"\btime\.(?:Sleep|After|NewTimer|NewTicker)\s*\("), "Direct timer/sleep; use virtual clock or testing/synctest"),
    Rule("go", "rng_and_order", "go.global_rand", _c(r"\b(?:math/rand|rand\.(?:Int|Intn|Int63|Float64|Read)|crypto/rand|uuid\.New\s*\()"), "Unseeded or global RNG/UUID; inject seeded source"),
    Rule("go", "external_io", "go.exec_command", _c(r"\bexec\.Command(?:Context)?\s*\("), "Direct OS subprocess; inject fail-closed runner"),
    Rule("go", "external_io", "go.net_dial", _c(r"\b(?:net\.(?:Dial|DialTimeout|Listen)|http\.(?:Get|Post|DefaultClient))\b"), "Direct OS network call; inject dialer/HTTP transport"),
    Rule("go", "global_state", "go.package_mutex", _c(r"^\s*var\s+\w+\s+(?:sync\.(?:Mutex|RWMutex|Once|Map)|atomic\.)"), "Package-level mutable state leaks across simulation runs"),
    # --- TypeScript / JavaScript ---
    Rule("ts", "wall_clock", "ts.date_now", _c(r"\b(?:Date\.now\s*\(|new\s+Date\s*\(\s*\)|performance\.now\s*\()"), "Direct wall-clock read; inject Clock"),
    Rule("ts", "wall_clock", "ts.raw_timer", _c(r"\b(?:setTimeout|setInterval)\s*\("), "Direct timer; route through virtual scheduler/clock"),
    Rule("ts", "rng_and_order", "ts.math_random", _c(r"\b(?:Math\.random\s*\(|crypto\.randomUUID\s*\(|randomBytes\s*\()"), "Unseeded entropy; inject seeded PRNG/IdGen"),
    Rule("ts", "external_io", "ts.child_process", _c(r"\b(?:child_process|execFile|execSync|spawnSync|\bspawn\s*\()"), "Direct OS subprocess; route through fail-closed CommandRunner"),
    Rule("ts", "external_io", "ts.raw_fetch", _c(r"\b(?:fetch\s*\(|new\s+WebSocket\s*\(|net\.createConnection\s*\()"), "Direct network I/O; inject transport seam"),
    # --- Python ---
    Rule("python", "wall_clock", "py.time_now", _c(r"\b(?:time\.(?:time|monotonic|perf_counter|sleep)\s*\(|datetime\.(?:now|utcnow)\s*\()"), "Direct wall-clock or sleep; inject Clock"),
    Rule("python", "rng_and_order", "py.random_uuid", _c(r"\b(?:random\.(?:random|randint|choice|shuffle|uniform)\s*\(|uuid\.uuid4\s*\(|os\.urandom\s*\()"), "Global/OS randomness; pass explicit random.Random(seed)"),
    Rule("python", "external_io", "py.subprocess", _c(r"\b(?:subprocess\.(?:run|Popen|check_output|check_call)|os\.system)\s*\("), "Direct OS subprocess; inject fail-closed runner"),
    Rule("python", "external_io", "py.raw_http", _c(r"\b(?:urllib\.request\.urlopen|requests\.(?:get|post|put|delete|request)|httpx\.)"), "Direct network call; inject HTTP transport seam"),
    Rule("python", "global_state", "py.global_keyword", _c(r"^\s*global\s+\w+"), "Module-global mutable state breaks isolated simulations"),
    # --- C / C++ ---
    Rule("cpp", "wall_clock", "cpp.chrono_now", _c(r"\b(?:system_clock|steady_clock|high_resolution_clock)::now\s*\("), "Direct std::chrono clock read; inject virtual Clock interface"),
    Rule("cpp", "wall_clock", "cpp.c_time", _c(r"(?<![.\w>])(?:gettimeofday|clock_gettime|timespec_get|std::time)\s*\(|(?<![.\w>])time\s*\(\s*(?:nullptr|NULL|0)\s*\)"), "Direct OS wall-clock call; inject virtual Clock"),
    Rule("cpp", "wall_clock", "cpp.sleep", _c(r"(?<![.\w>])(?:std::this_thread::sleep_(?:for|until)|usleep|nanosleep|sleep)\s*\("), "Blocking OS sleep bypasses virtual event-loop time"),
    Rule("cpp", "rng_and_order", "cpp.os_rng", _c(r"\b(?:std::random_device|arc4random(?:_buf|_uniform)?|getrandom)\b|(?<![.\w>])(?:std::)?(?:rand|random)\s*\(\s*\)"), "Unseeded or host OS RNG; inject seeded deterministic PRNG"),
    Rule("cpp", "rng_and_order", "cpp.unordered_container", _c(r"\bstd::unordered_(?:map|set|multimap|multiset)\b"), "Unordered hash container iteration order can break determinism if iterated"),
    Rule("cpp", "external_io", "cpp.subprocess", _c(r"(?<![.\w>])(?:std::system|system|popen|fork|execv|execvp|execve|posix_spawn)\s*\("), "Direct OS process spawn; route through fail-closed ProcessRunner"),
    Rule("cpp", "external_io", "cpp.raw_socket", _c(r"(?<![.\w>])(?:socket|getaddrinfo)\s*\(|::(?:connect|bind|accept)\s*\("), "Direct OS socket call; inject virtual network transport"),
    Rule("cpp", "background_thread", "cpp.thread_spawn", _c(r"\b(?:std::j?thread|pthread_create)\b"), "OS background thread races single-threaded deterministic simulation"),
    # --- Java ---
    Rule("java", "wall_clock", "java.system_time", _c(r"\bSystem\.(?:currentTimeMillis|nanoTime)\s*\("), "Direct wall/monotonic clock read; inject java.time.Clock"),
    Rule("java", "wall_clock", "java.time_now", _c(r"\b(?:Instant|LocalDateTime|OffsetDateTime|ZonedDateTime|LocalDate|LocalTime)\.now\s*\(\s*\)|\bnew\s+Date\s*\(\s*\)"), "Uninjected java.time/Date now(); pass Clock instance"),
    Rule("java", "wall_clock", "java.thread_sleep", _c(r"\bThread\.sleep\s*\("), "Blocking Thread.sleep bypasses virtual scheduler"),
    Rule("java", "rng_and_order", "java.unseeded_rng", _c(r"\b(?:new\s+(?:java\.util\.)?Random\s*\(\s*\)|new\s+SecureRandom\s*\(|ThreadLocalRandom\.current\s*\(|Math\.random\s*\(|UUID\.randomUUID\s*\()"), "Unseeded/host entropy; inject seeded Random/IdGen"),
    Rule("java", "rng_and_order", "java.hashmap", _c(r"\bnew\s+(?:HashMap|HashSet|ConcurrentHashMap)\s*(?:<|\()"), "Hash container iteration order can diverge; use LinkedHashMap/TreeMap when iterating"),
    Rule("java", "external_io", "java.process_exec", _c(r"\b(?:new\s+ProcessBuilder\s*\(|Runtime\.getRuntime\s*\(\s*\)\.exec\s*\()"), "Direct OS subprocess; inject fail-closed CommandRunner"),
    Rule("java", "external_io", "java.raw_net", _c(r"\b(?:new\s+(?:Socket|ServerSocket|DatagramSocket)\s*\(|HttpClient\.new(?:HttpClient|Builder)\s*\(|openConnection\s*\()"), "Direct OS network I/O; inject virtual transport seam"),
    Rule("java", "background_thread", "java.thread_spawn", _c(r"\b(?:new\s+Thread\s*\(|Executors\.new(?:Fixed|Cached|Single|Scheduled|Virtual)\w*\s*\(|CompletableFuture\.(?:runAsync|supplyAsync)\s*\()"), "Uncontrolled OS thread/executor races virtual time"),
    Rule("java", "global_state", "java.static_mutable", _c(r"\bstatic\s+(?!final\b)(?:volatile\s+)?(?:Atomic\w+|Map|HashMap|ConcurrentHashMap|List|Set|Queue)\b|\bstatic\s+final\s+(?:ConcurrentHashMap|HashMap|Atomic\w+)\b"), "Static mutable state leaks across simulated nodes"),
    # --- Kotlin ---
    Rule("kotlin", "wall_clock", "kotlin.system_time", _c(r"\b(?:System\.(?:currentTimeMillis|nanoTime)|(?:Instant|LocalDateTime|OffsetDateTime|ZonedDateTime|Clock\.System)\.now)\s*\("), "Direct wall-clock read; inject Clock"),
    Rule("kotlin", "wall_clock", "kotlin.thread_sleep", _c(r"\bThread\.sleep\s*\("), "Blocking Thread.sleep bypasses virtual coroutine/scheduler time"),
    Rule("kotlin", "rng_and_order", "kotlin.unseeded_rng", _c(r"\b(?:Random\.(?:Default|nextInt|nextLong|nextDouble|nextBytes)|ThreadLocalRandom\.current|UUID\.randomUUID|Math\.random)\b"), "Unseeded/default Random or UUID; inject seeded Random"),
    Rule("kotlin", "rng_and_order", "kotlin.hashmap", _c(r"\b(?:hashMapOf|hashSetOf|HashMap|ConcurrentHashMap)\s*(?:<|\()"), "Unordered hash map/set; prefer linkedMapOf/sortedMapOf when iterating"),
    Rule("kotlin", "external_io", "kotlin.process_exec", _c(r"\b(?:ProcessBuilder\s*\(|Runtime\.getRuntime\s*\(\s*\)\.exec\s*\()"), "Direct OS subprocess; inject fail-closed CommandRunner"),
    Rule("kotlin", "external_io", "kotlin.raw_net", _c(r"\b(?:Socket\s*\(|ServerSocket\s*\(|HttpClient\.new(?:HttpClient|Builder)\s*\()"), "Direct network I/O; inject transport seam"),
    Rule("kotlin", "background_thread", "kotlin.thread_spawn", _c(r"\b(?:thread\s*\(|Executors\.new\w+\s*\(|GlobalScope\.launch\b)"), "Uncontrolled background thread/GlobalScope races virtual time"),
    # --- Scala ---
    Rule("scala", "wall_clock", "scala.system_time", _c(r"\b(?:System\.(?:currentTimeMillis|nanoTime)|(?:Instant|LocalDateTime)\.now)\s*\("), "Direct wall-clock read; inject Clock"),
    Rule("scala", "wall_clock", "scala.thread_sleep", _c(r"\bThread\.sleep\s*\("), "Blocking Thread.sleep bypasses virtual time"),
    Rule("scala", "rng_and_order", "scala.unseeded_rng", _c(r"\b(?:scala\.util\.Random\.|new\s+Random\s*\(\s*\)|ThreadLocalRandom\.current|UUID\.randomUUID|Math\.random)\b"), "Unseeded RNG/UUID; inject seeded Random"),
    Rule("scala", "external_io", "scala.process_exec", _c(r"\b(?:ProcessBuilder\s*\(|Runtime\.getRuntime\s*\(\s*\)\.exec\s*\(|sys\.process\.)"), "Direct OS subprocess; inject fail-closed runner"),
    Rule("scala", "external_io", "scala.raw_net", _c(r"\b(?:new\s+(?:Socket|ServerSocket)\s*\(|HttpClient\.new(?:HttpClient|Builder)\s*\()"), "Direct network I/O; inject transport seam"),
    Rule("scala", "background_thread", "scala.thread_spawn", _c(r"\b(?:new\s+Thread\s*\(|Executors\.new\w+\s*\(|ExecutionContext\.Implicits\.global)\b"), "Global ExecutionContext/Thread races virtual time"),
    # --- C# ---
    Rule("csharp", "wall_clock", "csharp.datetime_now", _c(r"\b(?:DateTime|DateTimeOffset)\.(?:Now|UtcNow)\b|\bStopwatch\.(?:StartNew|GetTimestamp)\s*\("), "Direct wall/monotonic clock read; inject TimeProvider/IClock"),
    Rule("csharp", "wall_clock", "csharp.sleep", _c(r"\b(?:Thread\.Sleep|Task\.Delay)\s*\("), "Direct sleep/delay; route through virtual TimeProvider/scheduler"),
    Rule("csharp", "rng_and_order", "csharp.unseeded_rng", _c(r"\b(?:new\s+Random\s*\(\s*\)|Random\.Shared|RandomNumberGenerator\.(?:GetBytes|GetInt32|Create)|Guid\.NewGuid\s*\()"), "Unseeded Random/Guid; inject seeded Random/IdGen"),
    Rule("csharp", "external_io", "csharp.process_exec", _c(r"\bProcess\.Start\s*\("), "Direct OS subprocess; inject fail-closed runner"),
    Rule("csharp", "external_io", "csharp.raw_net", _c(r"\bnew\s+(?:HttpClient|TcpClient|TcpListener|UdpClient|Socket)\s*\("), "Direct OS network call; inject transport seam"),
    Rule("csharp", "background_thread", "csharp.thread_spawn", _c(r"\b(?:Task\.Run\s*\(|new\s+Thread\s*\(|ThreadPool\.QueueUserWorkItem\s*\()"), "Background thread-pool work races virtual time"),
    Rule("csharp", "global_state", "csharp.static_mutable", _c(r"\bstatic\s+(?:readonly\s+)?(?:ConcurrentDictionary|Dictionary|HashSet|List|SemaphoreSlim)\b"), "Static mutable collection leaks across simulated worlds"),
    # --- Zig ---
    Rule("zig", "wall_clock", "zig.std_time", _c(r"\bstd\.time\.(?:timestamp|milliTimestamp|microTimestamp|nanoTimestamp|Instant\.now|Timer\.start)\s*\("), "Direct OS clock read; inject Time/Clock interface"),
    Rule("zig", "wall_clock", "zig.thread_sleep", _c(r"\bstd\.Thread\.sleep\s*\("), "Blocking OS sleep bypasses virtual event loop"),
    Rule("zig", "rng_and_order", "zig.os_rng", _c(r"\b(?:std\.crypto\.random|std\.posix\.getrandom)\b"), "Direct OS entropy; inject seeded std.Random"),
    Rule("zig", "external_io", "zig.process_exec", _c(r"\bstd\.process\.Child\b"), "Direct OS subprocess; route through injected runner"),
    Rule("zig", "external_io", "zig.raw_net", _c(r"\bstd\.net\.(?:tcpConnectTo(?:Address|Host)|Address\.listen)\s*\("), "Direct OS network call; inject simulated MessageBus/IO"),
    Rule("zig", "background_thread", "zig.thread_spawn", _c(r"\bstd\.Thread\.spawn\s*\("), "OS thread spawn breaks single-threaded deterministic simulation"),
    # --- Swift ---
    Rule("swift", "wall_clock", "swift.date_now", _c(r"\b(?:Date\s*\(\s*\)|Date\.now|CFAbsoluteTimeGetCurrent\s*\(|(?:ContinuousClock|SuspendingClock)\s*\(\s*\))"), "Direct wall/monotonic clock read; inject Clock"),
    Rule("swift", "wall_clock", "swift.sleep", _c(r"\b(?:Task\.sleep|Thread\.sleepForTimeInterval)\s*\("), "Direct sleep; route through virtual Clock"),
    Rule("swift", "rng_and_order", "swift.os_rng", _c(r"\b(?:UUID\s*\(\s*\)|SystemRandomNumberGenerator\s*\(|(?:Int|UInt|Double|Float|Bool)\.random\s*\()"), "Unseeded entropy/UUID; inject seeded RandomNumberGenerator"),
    Rule("swift", "external_io", "swift.process_exec", _c(r"\bProcess\s*\(\s*\)"), "Direct OS subprocess; inject fail-closed runner"),
    Rule("swift", "external_io", "swift.raw_net", _c(r"\bURLSession\.shared\b"), "Direct network call via URLSession.shared; inject transport"),
    Rule("swift", "background_thread", "swift.thread_spawn", _c(r"\b(?:Task\.detached\b|DispatchQueue\.global\s*\(|Thread\.detachNewThread)"), "Uncontrolled background task/queue races virtual time"),
    # --- Ruby ---
    Rule("ruby", "wall_clock", "ruby.time_now", _c(r"\b(?:Time|DateTime|Date)\.(?:now|today)\b|\bProcess\.clock_gettime\s*\("), "Direct wall-clock read; inject Clock"),
    Rule("ruby", "wall_clock", "ruby.sleep", _c(r"(?<![.\w])sleep\s*(?:\(|\d)"), "Blocking sleep bypasses virtual time"),
    Rule("ruby", "rng_and_order", "ruby.rng", _c(r"\b(?:SecureRandom\.|Random\.new\s*\(\s*\))|(?<![.\w])rand\s*(?:\(|\b)"), "Unseeded/global RNG; inject Random.new(seed)"),
    Rule("ruby", "external_io", "ruby.subprocess", _c(r"\b(?:Open3\.(?:capture\w*|popen\w*)|Process\.spawn|IO\.popen)\b|(?<![.\w])(?:system|exec)\s*\("), "Direct OS subprocess; inject fail-closed runner"),
    Rule("ruby", "external_io", "ruby.raw_net", _c(r"\b(?:Net::HTTP\.(?:get|post|start|new)|TCPSocket\.new|TCPServer\.new)\b"), "Direct network I/O; inject transport seam"),
    Rule("ruby", "background_thread", "ruby.thread_spawn", _c(r"\bThread\.(?:new|start|fork)\b"), "OS thread spawn races virtual clock"),
    # --- Elixir ---
    Rule("elixir", "wall_clock", "elixir.time_now", _c(r"\b(?:System\.(?:system_time|monotonic_time|os_time)|(?:DateTime|NaiveDateTime)\.utc_now)\b|(?<!\w):(?:os\.timestamp|erlang\.system_time)\b"), "Direct clock read; inject Clock module/fn"),
    Rule("elixir", "wall_clock", "elixir.sleep", _c(r"(?:\bProcess\.sleep|(?<!\w):timer\.sleep)\s*\("), "Direct sleep bypasses virtual time"),
    Rule("elixir", "rng_and_order", "elixir.rng", _c(r"(?<!\w):(?:rand\.(?:uniform|bytes)|crypto\.strong_rand_bytes)\b|\bEnum\.random\b"), "Global/OS randomness; pass explicit seeded :rand state"),
    Rule("elixir", "external_io", "elixir.subprocess", _c(r"(?:\b(?:System\.cmd|Port\.open)|(?<!\w):os\.cmd)\s*\("), "Direct OS subprocess/port; inject fail-closed adapter"),
    Rule("elixir", "external_io", "elixir.raw_net", _c(r"(?<!\w):(?:gen_tcp\.(?:connect|listen)|httpc\.request)\b|\b(?:Req|HTTPoison)\.(?:get|post|request)\b"), "Direct network call; inject transport adapter"),
    # --- PHP ---
    Rule("php", "wall_clock", "php.time_now", _c(r"(?<![.\w>])(?:time|microtime|hrtime)\s*\(|\bnew\s+\\?DateTime(?:Immutable)?\s*\(\s*(?:\)|['\"]now['\"])"), "Direct wall-clock read; inject PSR-20 ClockInterface"),
    Rule("php", "wall_clock", "php.sleep", _c(r"(?<![.\w>])(?:sleep|usleep|time_nanosleep)\s*\("), "Blocking sleep bypasses virtual time"),
    Rule("php", "rng_and_order", "php.rng", _c(r"(?<![.\w>])(?:rand|mt_rand|random_int|random_bytes|uniqid)\s*\("), "Unseeded/OS RNG; inject seeded Random\\Randomizer"),
    Rule("php", "external_io", "php.subprocess", _c(r"(?<![.\w>])(?:exec|shell_exec|system|passthru|proc_open|popen)\s*\("), "Direct OS subprocess; inject fail-closed runner"),
    Rule("php", "external_io", "php.raw_net", _c(r"(?<![.\w>])(?:curl_exec|fsockopen|stream_socket_client)\s*\("), "Direct network I/O; inject HTTP/socket seam"),
)

# Heuristic patterns for dual-write crash windows (external side-effect + local DB commit in same file/window)
EXTERNAL_SIDE_EFFECT_RE = _c(
    r"\b(?:Command::new|exec\.Command|subprocess\.|ProcessBuilder|Process\.Start|System\.cmd|std\.process\.Child|"
    r"spawn\s*\(|fetch\s*\(|http\.|HttpClient|URLSession|send_request|"
    r"create_pr|merge_pr|git_push|push_branch|terminal\.run|terminal\.send|write_file|rename)\b"
)
LOCAL_COMMIT_RE = _c(
    r"\b(?:commit\s*\(|execute\s*\(|executeUpdate\s*\(|INSERT\s+INTO|UPDATE\s+\w+\s+SET|BEGIN\s+IMMEDIATE|"
    r"tx\.commit|SaveChanges(?:Async)?\s*\(|save_state|persist|flush_outbox)\b"
)


@dataclass
class Finding:
    file: str
    line: int
    language: str
    category: str
    rule_id: str
    snippet: str
    message: str


@dataclass
class DualWriteCandidate:
    file: str
    external_line: int
    external_snippet: str
    commit_line: int
    commit_snippet: str


def detect_languages_from_manifests(root: Path) -> list[str]:
    found: set[str] = set()
    if (root / "Cargo.toml").is_file():
        found.add("rust")
    if (root / "go.mod").is_file():
        found.add("go")
    if (root / "package.json").is_file() or (root / "tsconfig.json").is_file():
        found.add("ts")
    if (root / "pyproject.toml").is_file() or (root / "setup.py").is_file() or (root / "requirements.txt").is_file():
        found.add("python")
    if (root / "CMakeLists.txt").is_file() or (root / "meson.build").is_file():
        found.add("cpp")
    if (root / "pom.xml").is_file() or (root / "build.gradle").is_file():
        found.add("java")
    if (root / "build.gradle.kts").is_file():
        found.add("kotlin")
    if (root / "build.sbt").is_file():
        found.add("scala")
    if any(root.glob("*.csproj")) or any(root.glob("*.sln")):
        found.add("csharp")
    if (root / "build.zig").is_file() or (root / "build.zig.zon").is_file():
        found.add("zig")
    if (root / "Package.swift").is_file():
        found.add("swift")
    if (root / "Gemfile").is_file() or any(root.glob("*.gemspec")):
        found.add("ruby")
    if (root / "mix.exs").is_file():
        found.add("elixir")
    if (root / "composer.json").is_file():
        found.add("php")
    return sorted(found)


def is_test_path(rel: Path) -> bool:
    parts = {part.lower() for part in rel.parts[:-1]}
    if parts & TEST_DIR_NAMES:
        return True
    rel_posix = rel.as_posix()
    return any(rx.search(rel_posix) for rx in TEST_FILE_PATTERNS)


def iter_source_files(root: Path, include_tests: bool, scopes: list[str] | None) -> Iterable[Path]:
    scan_roots = [root / s for s in scopes] if scopes else [root]
    for base in scan_roots:
        if not base.exists():
            continue
        if base.is_file():
            if base.suffix.lower() in LANG_EXTENSIONS:
                yield base
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            rel_dir = Path(dirpath).relative_to(root)
            pruned = []
            for d in sorted(dirnames):
                if d in SKIP_DIRS or d.startswith("."):
                    continue
                if not include_tests and d.lower() in TEST_DIR_NAMES:
                    continue
                pruned.append(d)
            dirnames[:] = pruned
            for fname in sorted(filenames):
                full = Path(dirpath) / fname
                if full.suffix.lower() not in LANG_EXTENSIONS:
                    continue
                rel = rel_dir / fname if str(rel_dir) != "." else Path(fname)
                if not include_tests and is_test_path(rel):
                    continue
                yield full


def mask_source(text: str, lang: str) -> tuple[list[str], list[str]]:
    """Return line-aligned (code_only_lines, uncommented_lines).

    - `code_only_lines` blanks out both comments and string literals (used for nondeterminism rules).
    - `uncommented_lines` blanks out comments only while keeping strings intact (used for SQL dual-write matching).
    """
    n = len(text)
    code_only: list[str] = []
    uncommented: list[str] = []
    i = 0

    if lang in HASH_COMMENT_LANGS:
        in_comment = False
        quote = ""
        while i < n:
            ch = text[i]
            nxt = text[i + 1] if i + 1 < n else ""
            if ch == "\n":
                code_only.append("\n")
                uncommented.append("\n")
                in_comment = False
                if quote in ("'", '"'):
                    quote = ""
                i += 1
                continue
            if in_comment:
                code_only.append(" ")
                uncommented.append(" ")
                i += 1
                continue
            if quote in ('"""', "'''"):
                if text.startswith(quote, i):
                    code_only.extend("   ")
                    uncommented.extend(quote)
                    quote = ""
                    i += 3
                else:
                    code_only.append(" ")
                    uncommented.append(ch)
                    i += 1
                continue
            if quote:
                if ch == "\\" and nxt:
                    code_only.append(" ")
                    uncommented.append(ch)
                    if nxt == "\n":
                        i += 1
                    else:
                        code_only.append(" ")
                        uncommented.append(nxt)
                        i += 2
                else:
                    code_only.append(" ")
                    uncommented.append(ch)
                    if ch == quote:
                        quote = ""
                    i += 1
                continue
            if ch == "#":
                in_comment = True
                code_only.append(" ")
                uncommented.append(" ")
                i += 1
                continue
            tri = text[i : i + 3]
            if tri in ('"""', "'''"):
                quote = tri
                code_only.extend("   ")
                uncommented.extend(tri)
                i += 3
                continue
            if ch in ('"', "'"):
                quote = ch
                code_only.append(" ")
                uncommented.append(ch)
                i += 1
                continue
            code_only.append(ch)
            uncommented.append(ch)
            i += 1
        return "".join(code_only).splitlines(), "".join(uncommented).splitlines()

    # C-style comment/string masker (Rust, Go, TS/JS, C/C++, Java, Kotlin, Scala, C#, Zig, Swift, PHP)
    block_depth = 0
    in_line_comment = False
    quote = ""
    raw_term = ""
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch == "\n":
            code_only.append("\n")
            uncommented.append("\n")
            in_line_comment = False
            if quote and quote not in {"`", '"""', '@"'}:
                quote = ""
            i += 1
            continue
        if in_line_comment:
            code_only.append(" ")
            uncommented.append(" ")
            i += 1
            continue
        if block_depth:
            if ch == "/" and nxt == "*" and lang in NESTED_BLOCK_COMMENT_LANGS:
                code_only.extend("  ")
                uncommented.extend("  ")
                block_depth += 1
                i += 2
            elif ch == "*" and nxt == "/":
                code_only.extend("  ")
                uncommented.extend("  ")
                block_depth -= 1
                i += 2
            else:
                code_only.append(" ")
                uncommented.append(" ")
                i += 1
            continue
        if raw_term:
            if text.startswith(raw_term, i):
                code_only.extend(" " * len(raw_term))
                uncommented.extend(raw_term)
                i += len(raw_term)
                raw_term = ""
            else:
                code_only.append(" ")
                uncommented.append(ch)
                i += 1
            continue
        if quote == '"""':
            if text.startswith('"""', i):
                code_only.extend("   ")
                uncommented.extend('"""')
                quote = ""
                i += 3
            else:
                code_only.append(" ")
                uncommented.append(ch)
                i += 1
            continue
        if quote == '@"':
            code_only.append(" ")
            uncommented.append(ch)
            if ch == '"' and nxt == '"':
                code_only.append(" ")
                uncommented.append(nxt)
                i += 2
            else:
                if ch == '"':
                    quote = ""
                i += 1
            continue
        if quote:
            if ch == "\\" and quote != "`" and nxt:
                code_only.append(" ")
                uncommented.append(ch)
                if nxt == "\n":
                    i += 1
                else:
                    code_only.append(" ")
                    uncommented.append(nxt)
                    i += 2
            else:
                code_only.append(" ")
                uncommented.append(ch)
                if ch == quote:
                    quote = ""
                i += 1
            continue
        if lang == "rust":
            rm = RUST_RAW_STRING_RE.match(text, i)
            if rm:
                tok = rm.group(0)
                code_only.extend(" " * len(tok))
                uncommented.extend(tok)
                raw_term = f'"{rm.group(1)}'
                i += len(tok)
                continue
            if ch == "'":
                lm = RUST_LIFETIME_RE.match(text, i)
                if lm:
                    tok = lm.group(0)
                    following = text[i + len(tok) : i + len(tok) + 1]
                    if following != "'":
                        code_only.extend(tok)
                        uncommented.extend(tok)
                        i += len(tok)
                        continue
        if lang == "csharp" and ch == "@" and nxt == '"':
            code_only.extend("  ")
            uncommented.extend('@"')
            quote = '@"'
            i += 2
            continue
        if text[i : i + 3] == '"""' and lang in {"java", "kotlin", "scala", "swift"}:
            code_only.extend("   ")
            uncommented.extend('"""')
            quote = '"""'
            i += 3
            continue
        if ch == "/" and nxt == "/":
            code_only.extend("  ")
            uncommented.extend("  ")
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*" and lang != "zig":
            code_only.extend("  ")
            uncommented.extend("  ")
            block_depth = 1
            i += 2
            continue
        if lang == "php" and ch == "#" and nxt != "[":
            code_only.append(" ")
            uncommented.append(" ")
            in_line_comment = True
            i += 1
            continue
        if ch in {'"', "'", "`"}:
            quote = ch
            code_only.append(" ")
            uncommented.append(ch)
            i += 1
            continue
        code_only.append(ch)
        uncommented.append(ch)
        i += 1

    return "".join(code_only).splitlines(), "".join(uncommented).splitlines()


def strip_inline_test_lines(lang: str, code_lines: list[str]) -> set[int]:
    """Return 1-based line numbers belonging to inline test blocks (Rust #[cfg(test)], Zig test blocks)."""
    skipped: set[int] = set()
    if lang == "rust":
        in_test = False
        brace_depth = 0
        saw_brace = False
        for idx, line in enumerate(code_lines, start=1):
            stripped = line.strip()
            if not in_test and re.match(r"^#\[cfg\([^)]*\btest\b[^)]*\)\]", stripped):
                in_test = True
                brace_depth = 0
                saw_brace = False
                skipped.add(idx)
                continue
            if in_test:
                skipped.add(idx)
                opens = line.count("{")
                closes = line.count("}")
                if opens:
                    saw_brace = True
                brace_depth += opens - closes
                if saw_brace and brace_depth <= 0:
                    in_test = False
                elif not saw_brace and stripped.endswith(";"):
                    in_test = False
    elif lang == "zig":
        in_test = False
        brace_depth = 0
        saw_brace = False
        for idx, line in enumerate(code_lines, start=1):
            stripped = line.strip()
            if not in_test and re.match(r"^test\b", stripped):
                in_test = True
                brace_depth = 0
                saw_brace = False
            if in_test:
                skipped.add(idx)
                opens = line.count("{")
                closes = line.count("}")
                if opens:
                    saw_brace = True
                brace_depth += opens - closes
                if saw_brace and brace_depth <= 0:
                    in_test = False
    return skipped


def scan_repo(
    root: Path,
    languages: list[str] | None,
    scopes: list[str] | None,
    include_tests: bool,
    max_per_category: int,
    max_dual_writes: int = 100,
) -> dict:
    selected = set(languages) if languages else None
    rules_by_lang: dict[str, list[Rule]] = {}
    for r in RULES:
        if selected is None or r.language in selected:
            rules_by_lang.setdefault(r.language, []).append(r)

    findings: list[Finding] = []
    dual_writes: list[DualWriteCandidate] = []
    files_scanned = 0
    seen_langs: set[str] = set()

    for path in iter_source_files(root, include_tests=include_tests, scopes=scopes):
        lang = LANG_EXTENSIONS[path.suffix.lower()]
        if selected is not None and lang not in selected:
            continue
        seen_langs.add(lang)
        files_scanned += 1
        rel = str(path.relative_to(root))
        try:
            raw_text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        raw_lines = raw_text.splitlines()
        code_lines, uncommented_lines = mask_source(raw_text, lang)
        # Pad in case trailing newline differences occur
        while len(code_lines) < len(raw_lines):
            code_lines.append("")
        while len(uncommented_lines) < len(raw_lines):
            uncommented_lines.append("")

        skip_lines = strip_inline_test_lines(lang, code_lines) if not include_tests else set()
        lang_rules = rules_by_lang.get(lang, [])

        ext_hits: list[tuple[int, str]] = []
        commit_hits: list[tuple[int, str]] = []

        for idx in range(len(raw_lines)):
            lineno = idx + 1
            if lineno in skip_lines:
                continue
            code_line = code_lines[idx]
            uncommented_line = uncommented_lines[idx]
            if not uncommented_line.strip():
                continue
            raw_snip = raw_lines[idx].strip()

            if code_line.strip():
                for rule in lang_rules:
                    if rule.pattern.search(code_line):
                        findings.append(
                            Finding(
                                file=rel,
                                line=lineno,
                                language=lang,
                                category=rule.category,
                                rule_id=rule.rule_id,
                                snippet=raw_snip[:140],
                                message=rule.message,
                            )
                        )
            if EXTERNAL_SIDE_EFFECT_RE.search(uncommented_line):
                ext_hits.append((lineno, raw_snip[:120]))
            if LOCAL_COMMIT_RE.search(uncommented_line):
                commit_hits.append((lineno, raw_snip[:120]))

        # Detect all distinct external side-effects with a nearby local DB commit within 45 lines
        if ext_hits and commit_hits:
            seen_pairs: set[tuple[int, int]] = set()
            for el, es in ext_hits:
                closest_commit: tuple[int, int, str] | None = None
                for cl, cs in commit_hits:
                    dist = abs(cl - el)
                    if 0 < dist <= 45:
                        if closest_commit is None or dist < closest_commit[0]:
                            closest_commit = (dist, cl, cs)
                if closest_commit is not None:
                    _, cl, cs = closest_commit
                    pair_key = (el, cl)
                    if pair_key not in seen_pairs:
                        seen_pairs.add(pair_key)
                        dual_writes.append(DualWriteCandidate(rel, el, es, cl, cs))

    detected = sorted(selected) if selected is not None else (sorted(seen_langs) or detect_languages_from_manifests(root))

    by_category: dict[str, list[Finding]] = {}
    for f in findings:
        by_category.setdefault(f.category, []).append(f)

    summary_counts = {cat: len(items) for cat, items in sorted(by_category.items())}
    truncated_findings = {
        cat: [asdict(item) for item in items[:max_per_category]]
        for cat, items in sorted(by_category.items())
    }

    return {
        "schema_version": 2,
        "kind": "dst.audit",
        "ok": True,
        "verdict": "PASS",
        "repo": str(root),
        "languages": detected,
        "scopes": scopes or ["."],
        "files_scanned": files_scanned,
        "total_findings": len(findings),
        "counts_by_category": summary_counts,
        "findings_by_category": truncated_findings,
        "dual_write_candidates": [asdict(dw) for dw in dual_writes[:max_dual_writes]],
        "total_dual_write_candidates": len(dual_writes),
    }


def render_markdown(report: dict) -> str:
    lines = [
        f"# Nondeterminism & Seam Audit (`{Path(report['repo']).name}`)",
        "",
        f"- Languages: `{', '.join(report['languages']) or 'none'}`",
        f"- Scopes: `{', '.join(report['scopes'])}`",
        f"- Production source files scanned: `{report['files_scanned']}`",
        f"- Total findings: `{report['total_findings']}`",
        f"- Dual-write crash window candidates: `{report['total_dual_write_candidates']}`",
        "",
    ]
    if report["counts_by_category"]:
        lines.append("## Summary by Category")
        for cat, count in report["counts_by_category"].items():
            lines.append(f"- `{cat}`: {count}")
        lines.append("")

    for cat, items in report["findings_by_category"].items():
        total = report["counts_by_category"][cat]
        lines.append(f"## {cat} (showing {len(items)} / {total})")
        for item in items:
            lines.append(f"- `{item['file']}:{item['line']}` (`{item['rule_id']}`): `{item['snippet']}`")
        lines.append("")

    if report["dual_write_candidates"]:
        lines.append(f"## Dual-Write Crash Window Candidates (showing {len(report['dual_write_candidates'])} / {report['total_dual_write_candidates']})")
        for dw in report["dual_write_candidates"]:
            lines.append(
                f"- `{dw['file']}`: external L{dw['external_line']} (`{dw['external_snippet']}`) <-> commit L{dw['commit_line']} (`{dw['commit_snippet']}`)"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Target repository path (default: cwd)")
    parser.add_argument("--lang", action="append", choices=list(ALL_LANGUAGES), help="Limit to specific language(s)")
    parser.add_argument("--scope", action="append", help="Relative subdirectory or file path(s) to scan")
    parser.add_argument("--include-tests", action="store_true", help="Include test files and inline test blocks")
    parser.add_argument("--max-per-category", type=int, default=25, help="Max findings displayed per category (default: 25)")
    parser.add_argument("--max-dual-writes", type=int, default=100, help="Max dual-write candidates displayed (default: 100)")
    parser.add_argument("--format", choices=["markdown", "json"], default="markdown")
    parser.add_argument("--strict-categories", help="Comma-separated categories that must have 0 findings (exit code 1 otherwise)")
    args = parser.parse_args()

    root = args.repo.resolve()
    if not root.is_dir():
        print(f"Error: repository directory not found: {root}", file=sys.stderr)
        return 2

    report = scan_repo(
        root=root,
        languages=args.lang,
        scopes=args.scope,
        include_tests=args.include_tests,
        max_per_category=args.max_per_category,
        max_dual_writes=args.max_dual_writes,
    )

    violated: dict[str, int] = {}
    if args.strict_categories:
        strict = {c.strip() for c in args.strict_categories.split(",") if c.strip()}
        violated = {c: report["counts_by_category"].get(c, 0) for c in strict if report["counts_by_category"].get(c, 0) > 0}
        if violated:
            report["ok"] = False
            report["verdict"] = "FAIL_STRICT_CATEGORIES"
            report["strict_violations"] = violated

    if args.format == "json":
        print(json.dumps(report, indent=2))
    else:
        print(render_markdown(report))

    if violated:
        print(f"Strict nondeterminism gate failed: {violated}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
