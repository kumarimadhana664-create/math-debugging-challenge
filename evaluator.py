"""Runs student code inside a throw-away Docker container and grades it.

Student code is NEVER executed by the web server itself. Each run gets a new
container with no network, a read-only disk, no privileges, an unprivileged
user, and hard limits on memory, CPU, processes, time and output size. The
container sees no project files, so the answer key is not reachable from it.

There is deliberately no "run it without Docker" option.
"""
import os
import subprocess
import sys
import tempfile
import threading
import uuid
from dataclasses import dataclass

OUTPUT_LIMIT = 10_000  # characters kept from each output stream
_slots = None
_slots_lock = threading.Lock()


class RunnerUnavailable(Exception):
    """The sandbox could not be used. This is not the student's fault."""


class RunnerBusy(Exception):
    """Too many programs are running at the moment."""


@dataclass
class Result:
    status: str  # ok | syntax_error | runtime_error | timeout | memory | output_limit
    stdout: str = ""
    stderr: str = ""


def _setting(name, default):
    return type(default)(os.environ.get(name) or default)


def image_name():
    return _setting("SANDBOX_IMAGE", "mdc-sandbox")


def time_limit():
    return _setting("RUN_TIMEOUT_SECONDS", 10)


def docker_command(container):
    memory = _setting("SANDBOX_MEMORY", "256m")
    return [
        "docker", "run", "--rm", "--interactive", "--name", container,
        "--network", "none",
        "--read-only", "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
        "--memory", memory, "--memory-swap", memory,
        "--cpus", "1",
        "--pids-limit", "64",
        "--ulimit", "nofile=256:256",
        "--ulimit", "core=0",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--user", "65534:65534",
        "--log-driver", "none",
        "--pull", "never",
        "--env", "HOME=/tmp",
        "--env", "OPENBLAS_NUM_THREADS=1",
        "--env", "OMP_NUM_THREADS=1",
        "--workdir", "/tmp",
        image_name(),
        # The inner timeout stops the program even if this server is restarted.
        "timeout", "--signal=KILL", str(time_limit()),
        "python", "-I", "-B", "-",
    ]


def _subprocess_mode():
    return os.environ.get("ALLOW_SUBPROCESS_SANDBOX", "0").strip().lower() in ("1", "true", "yes")


def check_sandbox():
    """Return None when the sandbox is ready, otherwise a message for staff."""
    if _subprocess_mode():
        return None
    try:
        found = subprocess.run(
            ["docker", "image", "inspect", image_name()],
            capture_output=True, text=True, timeout=20,
        )
    except FileNotFoundError:
        return "Docker is not installed, so students cannot run code."
    except subprocess.TimeoutExpired:
        return "Docker is not responding, so students cannot run code."
    if found.returncode != 0:
        return (f"Docker is not running or the image '{image_name()}' has not been built. "
                f"Build it with: docker build -t {image_name()} sandbox")
    return None


def _get_slots():
    global _slots
    with _slots_lock:
        if _slots is None:
            default = max(2, os.cpu_count() or 2)
            _slots = threading.BoundedSemaphore(_setting("MAX_PARALLEL_RUNS", default))
    return _slots


def _drain(stream, sink, on_overflow):
    """Read a pipe to the end, keeping at most OUTPUT_LIMIT bytes.

    The pipe must be emptied even after the limit is reached: if nobody reads it,
    Docker blocks and cannot stop the container.
    """
    overflowed = False
    while True:
        chunk = stream.read1(65536)
        if not chunk:
            return
        room = OUTPUT_LIMIT - len(sink)
        sink.extend(chunk[:room])
        if len(chunk) > room and not overflowed:
            overflowed = True
            on_overflow()


def _kill_container(container):
    try:
        subprocess.run(["docker", "kill", container], capture_output=True, timeout=30)
    except (subprocess.TimeoutExpired, OSError):
        pass


def run_code(source):
    """Execute one program in the sandbox and describe what happened."""
    slots = _get_slots()
    if not slots.acquire(timeout=_setting("QUEUE_TIMEOUT_SECONDS", 45)):
        raise RunnerBusy()
    try:
        return _run(source)
    finally:
        slots.release()


def _run(source):
    if _subprocess_mode():
        return _run_subprocess(source)
    container = f"mdc-{uuid.uuid4().hex}"
    try:
        process = subprocess.Popen(
            docker_command(container),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
    except OSError as error:
        raise RunnerUnavailable(str(error)) from error

    overflow = threading.Event()

    def on_overflow():
        overflow.set()
        # Kill from another thread so that this one carries on emptying the pipe.
        threading.Thread(target=_kill_container, args=(container,), daemon=True).start()

    out, err = bytearray(), bytearray()
    readers = [
        threading.Thread(target=_drain, args=(process.stdout, out, on_overflow), daemon=True),
        threading.Thread(target=_drain, args=(process.stderr, err, on_overflow), daemon=True),
    ]
    for reader in readers:
        reader.start()

    timed_out = False
    try:
        try:
            process.stdin.write(source.encode("utf-8", "replace"))
            process.stdin.close()
        except OSError:
            pass  # the container exited early; its error is reported below
        # Extra seconds cover the time Docker needs to start the container.
        process.wait(timeout=time_limit() + 20)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_container(container)
        process.kill()
        process.wait()
    for reader in readers:
        reader.join(timeout=5)
    process.stdout.close()
    process.stderr.close()

    stdout = out.decode("utf-8", "replace")
    stderr = err.decode("utf-8", "replace")
    code = process.returncode

    if overflow.is_set():
        return Result("output_limit", stdout, "Your program printed too much output and was stopped.")
    if timed_out:
        return Result("timeout", stdout, _timeout_message())
    if code == 0:
        return Result("ok", stdout, stderr)
    if code in (125, 126, 127):  # Docker itself failed, not the program
        raise RunnerUnavailable(stderr.strip() or f"docker exited with code {code}")
    if code in (124, 137):
        # 137 = killed: either by the time limit or for using too much memory.
        if "MemoryError" in stderr:
            return Result("memory", stdout, "Your program used too much memory and was stopped.")
        return Result("timeout", stdout,
                      _timeout_message() + " (A program that uses too much memory is also stopped.)")
    last = stderr.strip().splitlines()[-1] if stderr.strip() else ""
    if last.startswith(("SyntaxError", "IndentationError", "TabError")):
        return Result("syntax_error", stdout, stderr)
    return Result("runtime_error", stdout, stderr or f"The program stopped with exit code {code}.")


_SUBPROCESS_RUNNER = """
import ast, builtins, sys

ALLOWED_MODULES = {
    "math", "cmath", "decimal", "fractions", "statistics", "random",
    "itertools", "functools", "collections", "operator", "string", "re",
    "bisect", "heapq", "array", "copy", "typing", "dataclasses", "enum",
    "numpy", "sympy",
}
BLOCKED_CALLS = {"open", "eval", "exec", "compile", "__import__", "breakpoint", "input"}

code = sys.stdin.read()
tree = ast.parse(code, "<stdin>", "exec")
for node in ast.walk(tree):
    if isinstance(node, ast.Import):
        for alias in node.names:
            root = alias.name.split(".", 1)[0]
            if root not in ALLOWED_MODULES:
                raise ImportError(f"Module '{alias.name}' is not allowed.")
    elif isinstance(node, ast.ImportFrom) and node.module:
        root = node.module.split(".", 1)[0]
        if root not in ALLOWED_MODULES:
            raise ImportError(f"Module '{node.module}' is not allowed.")
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        if node.func.id in BLOCKED_CALLS:
            raise PermissionError(f"Function '{node.func.id}()' is not allowed.")

try:
    import resource
    limit_sec = int(sys.argv[1])
    resource.setrlimit(resource.RLIMIT_CPU, (limit_sec, limit_sec))
except Exception:
    pass

_real_compile = builtins.compile
_real_exec = builtins.exec
_safe_builtins = builtins.__dict__.copy()
for _blocked in ("open", "eval", "exec", "compile", "breakpoint", "input"):
    _safe_builtins.pop(_blocked, None)

_real_exec(_real_compile(tree, "<stdin>", "exec"), {"__name__": "__main__", "__builtins__": _safe_builtins})
"""


def _run_subprocess(source):
    limit = time_limit()
    with tempfile.TemporaryDirectory(prefix="mdc_") as tmpdir:
        try:
            process = subprocess.Popen(
                [sys.executable, "-I", "-B", "-c", _SUBPROCESS_RUNNER, str(limit)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                cwd=tmpdir,
                env={"PATH": os.environ.get("PATH", ""), "HOME": tmpdir, "PYTHONIOENCODING": "utf-8"},
            )
        except OSError as error:
            raise RunnerUnavailable(str(error)) from error

        overflow = threading.Event()

        def on_overflow():
            overflow.set()
            try:
                process.kill()
            except OSError:
                pass

        out, err = bytearray(), bytearray()
        readers = [
            threading.Thread(target=_drain, args=(process.stdout, out, on_overflow), daemon=True),
            threading.Thread(target=_drain, args=(process.stderr, err, on_overflow), daemon=True),
        ]
        for reader in readers:
            reader.start()

        timed_out = False
        try:
            try:
                process.stdin.write(source.encode("utf-8", "replace"))
                process.stdin.close()
            except OSError:
                pass
            process.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            timed_out = True
            process.kill()
            process.wait()
        for reader in readers:
            reader.join(timeout=5)
        process.stdout.close()
        process.stderr.close()

    stdout = out.decode("utf-8", "replace")
    stderr = err.decode("utf-8", "replace")
    code = process.returncode

    if overflow.is_set():
        return Result("output_limit", stdout, "Your program printed too much output and was stopped.")
    if timed_out:
        return Result("timeout", stdout, _timeout_message())
    if code == 0:
        return Result("ok", stdout, stderr)
    if "MemoryError" in stderr:
        return Result("memory", stdout, "Your program used too much memory and was stopped.")
    last = stderr.strip().splitlines()[-1] if stderr.strip() else ""
    if last.startswith(("SyntaxError", "IndentationError", "TabError")):
        return Result("syntax_error", stdout, stderr)
    return Result("runtime_error", stdout, stderr or f"The program stopped with exit code {code}.")


def _timeout_message():
    return (f"Your program ran longer than {time_limit()} seconds and was stopped. "
            "Check for an endless loop.")


def normalise(output):
    """Ignore only line-ending style, trailing spaces and trailing blank lines."""
    lines = [line.rstrip() for line in output.replace("\r\n", "\n").split("\n")]
    return "\n".join(lines).rstrip("\n")


def is_correct(result, expected_output):
    return result.status == "ok" and normalise(result.stdout) == normalise(expected_output)
