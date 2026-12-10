# Runs FasterCap on the FasterCap .lst input files produced by
# run_fastercap_conversion.py.
#
# Universal2FasterCapConverter.py writes its output using the same base
# filename as the input Universal Format file - "wires" - with a ".lst"
# extension. This script matches on that extension by default when given
# a folder; pass a file_extension if your converted files are named
# differently.
#
# Usage:
#     python3 run_fastercap_solver.py <fastercap_executable> [fastercap_file_or_folder] [file_extension] [--threads N]
#
# <fastercap_executable>     required; path to (or name of) the FasterCap
#                            executable to run, e.g. /opt/fastercap/FasterCap
# [fastercap_file_or_folder] optional; either a single .lst file to run
#                            FasterCap on directly, or a folder to walk.
#                            Defaults to ./output next to this script (same
#                            default as run_fastercap_conversion.py)
# [file_extension]          optional; only used when the file/folder argument
#                            is a folder. Defaults to "lst"
# [--threads N]             optional; sets OMP_NUM_THREADS=N for the
#                            FasterCap subprocess only (does not affect
#                            your shell's environment). FasterCap doesn't
#                            expose a thread-count CLI flag of its own;
#                            it's built with OpenMP, so this is the
#                            standard way to cap it. Can appear anywhere
#                            in the argument list. If omitted, FasterCap
#                            runs with whatever OMP_NUM_THREADS (if any)
#                            is already set in your shell - same as
#                            before this flag was added.


import sys
import os
import shlex
import subprocess
import shutil
import time

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_INPUT = os.path.join(SCRIPT_DIR, "output")
DEFAULT_EXTENSION = "lst"


DEFAULT_FC_ARGS = "-a0.001"

def log_path_for(filepath):
    return os.path.splitext(filepath)[0] + ".log"


def is_done(filepath, cmd_line):
    # A pattern is done if its log ran the same command and exited 0.
    log_path = log_path_for(filepath)
    if not os.path.exists(log_path):
        return False
    with open(log_path, encoding="utf-8", errors="replace") as f:
        head = [f.readline() for _ in range(2)]
    return head[0].startswith(f"Command: {cmd_line}") and head[1].strip() == "Exit code: 0"


def run_fastercap(filepath, executable, num_threads=None, fc_args=DEFAULT_FC_ARGS, tmpdir=None):
    file_dir = os.path.dirname(filepath)
    filename = os.path.basename(filepath)

    env = None
    if num_threads is not None or tmpdir is not None:
        # Copy the parent environment and override just what is asked for,
        # for this subprocess only - doesn't touch the calling shell's env.
        env = os.environ.copy()
        if num_threads is not None:
            env["OMP_NUM_THREADS"] = str(num_threads)
        if tmpdir is not None:
            # FasterCap puts its out-of-core files in the wxWidgets temp
            # folder, which is $TMPDIR on Linux (default /tmp)
            env["TMPDIR"] = tmpdir

    # FasterCap reads/writes the panel files it references (Dielectrics/,
    # Wires/) relative to the current working directory, so run from the
    # folder containing the .lst file, same as run_raphael_fx.py does for
    # raphael_fx.
    cmd = [executable, "-b"] + shlex.split(fc_args) + [filename]
    result = subprocess.run(
        cmd,
        cwd=file_dir,
        capture_output=True,
        text=True,
        env=env,
    )

    log_path = log_path_for(filepath)
    with open(log_path, "w") as log_file:
        notes = []
        if num_threads is not None:
            notes.append(f"OMP_NUM_THREADS={num_threads}")
        if tmpdir is not None:
            notes.append(f"TMPDIR={tmpdir}")
        note = f" ({', '.join(notes)})" if notes else ""
        log_file.write(f"Command: {' '.join(cmd)}{note}\n")
        log_file.write(f"Exit code: {result.returncode}\n\n")
        log_file.write("--- stdout ---\n")
        log_file.write(result.stdout or "")
        log_file.write("\n--- stderr ---\n")
        log_file.write(result.stderr or "")

    return result, log_path


def main():
    raw_args = sys.argv[1:]

    def pop_option(name, needs_value=True):
        # Pull an option out of the argument list, wherever it appears, so
        # positional argument parsing below stays unaffected by its position.
        if name not in raw_args:
            return None
        idx = raw_args.index(name)
        if not needs_value:
            del raw_args[idx]
            return True
        if idx + 1 >= len(raw_args):
            print(f"ERROR: {name} requires a value")
            sys.exit(1)
        value = raw_args[idx + 1]
        del raw_args[idx:idx + 2]
        return value

    num_threads = pop_option("--threads")
    if num_threads is not None:
        try:
            num_threads = int(num_threads)
        except ValueError:
            print("ERROR: --threads requires an integer argument, e.g. --threads 4")
            sys.exit(1)
    fc_args = pop_option("--fc-args")
    if fc_args is None:
        fc_args = DEFAULT_FC_ARGS
    tmpdir = pop_option("--tmpdir")
    if tmpdir is not None:
        tmpdir = os.path.abspath(tmpdir)
        os.makedirs(tmpdir, exist_ok=True)
    skip_done = pop_option("--skip-done", needs_value=False) is True

    if len(raw_args) < 1:
        print("Usage: python3 run_fastercap.py <fastercap_executable> [fastercap_file_or_folder] [file_extension]")
        print("                                [--threads N] [--fc-args \"<FasterCap flags>\"] [--tmpdir DIR] [--skip-done]")
        print("")
        print("<fastercap_executable>     required; path to (or name of) the FasterCap executable")
        print("[fastercap_file_or_folder] optional; defaults to ./output next to this script")
        print("[file_extension]          optional; defaults to 'lst' (only used for folders)")
        print("[--threads N]             optional; sets OMP_NUM_THREADS=N for FasterCap only")
        print(f"[--fc-args \"...\"]         optional; FasterCap flags after -b (default \"{DEFAULT_FC_ARGS}\"),")
        print("                          e.g. \"-a0.001 -g\" for the Galerkin scheme")
        print("[--tmpdir DIR]            optional; folder for FasterCap's out-of-core files ($TMPDIR)")
        print("[--skip-done]             optional; skip patterns whose log ran the same command with exit 0")
        sys.exit(1)

    executable = raw_args[0]
    fastercap_input = raw_args[1] if len(raw_args) >= 2 else DEFAULT_INPUT
    extension = raw_args[2] if len(raw_args) >= 3 else DEFAULT_EXTENSION

    resolved_executable = shutil.which(executable)
    if resolved_executable is None:
        print(f"FasterCap executable not found: {executable}")
        print("Pass the full path if it isn't on your PATH.")
        sys.exit(1)
    executable = os.path.abspath(resolved_executable)

    if os.path.isfile(fastercap_input):
        target_files = [fastercap_input]
    elif os.path.isdir(fastercap_input):
        target_files = []
        for root, _, files in os.walk(fastercap_input):
            for f in files:
                if f.endswith(f".{extension}"):
                    target_files.append(os.path.join(root, f))

        if not target_files:
            print(f"No '.{extension}' files found under {fastercap_input}")
            sys.exit(1)
    else:
        print(f"FasterCap input file or folder not found: {fastercap_input}!")
        sys.exit(1)

    target_files.sort()
    thread_note = f" with OMP_NUM_THREADS={num_threads}" if num_threads is not None else ""
    print(f"Running FasterCap ({executable} -b {fc_args}) on {len(target_files)} file(s){thread_note}")
    if tmpdir is not None:
        print(f"Out-of-core files in {tmpdir}")
    print("", flush=True)

    failures = []
    skipped = 0
    for i, filepath in enumerate(target_files, start=1):
        cmd_line = " ".join([executable, "-b"] + shlex.split(fc_args) + [os.path.basename(filepath)])
        if skip_done and is_done(filepath, cmd_line):
            skipped += 1
            continue
        print(f"  [{i}/{len(target_files)}] {time.strftime('%Y-%m-%d %H:%M:%S')} {filepath}", flush=True)
        result, log_path = run_fastercap(filepath, executable, num_threads, fc_args, tmpdir)
        print(f"    log: {log_path}", flush=True)
        if result.returncode != 0:
            failures.append(filepath)
            print(f"    FAILED (exit {result.returncode})")
            if result.stderr:
                print(f"    {result.stderr.strip()}")

    print("")
    if skipped:
        print(f"Skipped {skipped} file(s) already done with the same command")
    if failures:
        print(f"Done: {len(failures)} of {len(target_files)} file(s) failed:")
        for f in failures:
            print(f"  {f}")
        sys.exit(1)

    print(f"Done: FasterCap ran successfully on all {len(target_files)} file(s)")


if __name__ == "__main__":
    main()