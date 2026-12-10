# examples/fastercap-conversion/

Example showing the Universal Format → FasterCap conversion step, using
`converters/fastercap/src/Universal2FasterCap.py`.

## What this is

A runnable demonstration of one step in the flow: turning a folder of
Universal Format pattern files into FasterCap input files (`.lst` files
plus their referenced `Dielectrics/` and `Wires/` panel geometry files),
using `converters/fastercap/src/Universal2FasterCap.py`. It
assumes you already have Universal Format files ready (it does not
generate patterns itself).

If you need to generate patterns first, see `external/openroad-patterns/`.
For the whole flow, from pattern generation to reading the capacitance
matrix, see the [tutorial](../../tutorial/openrcx-to-fastercap/README.md).

## Status

The FasterCap converter is a work in progress. It has been run on the
OpenRCX `Over`, `Under`, `UnderDiag` and `OverUnder` patterns of the sky130A
and IHP SG13G2 process stacks.

## Prerequisites

- Python 3
- A folder of Universal Format "wires" files (see the Universal Format
  specification for the expected structure: GROUND_PLANE, DIELECTRIC,
  WIRE, WINDOW_BBOX / SIM_WIN_EXT directives)
- The FasterCap executable, if you also want to run `run_fastercap.py`

## Usage

From the repo root:

```bash
python3 examples/fastercap-conversion/run_fastercap_conversion.py <universal_format_folder> <heights_reference> <2D|3D> [<output_folder>]
```

- `<heights_reference>` is `normalized` or `standard`
- `<2D|3D>` selects the geometry mode
- `<output_folder>` defaults to `examples/fastercap-conversion/output/`.
  Give it as an **absolute path**: the `.lst` files refer to their panel
  files through it, and FasterCap is run from each `.lst` file's folder.

To then run FasterCap on the converted files:

```bash
python3 examples/fastercap-conversion/run_fastercap.py <fastercap_executable> [<fastercap_file_or_folder>] [<file_extension>] \
  [--fc-args "<FasterCap flags>"] [--threads N] [--tmpdir DIR] [--skip-done]
```

- `<fastercap_executable>` can be a path or a name resolved from `PATH`.
- `<fastercap_file_or_folder>` is one `.lst` file or a folder to search;
  defaults to `examples/fastercap-conversion/output/`.
- `<file_extension>` is the extension matched in a folder; defaults to `lst`.
- `--fc-args` sets the FasterCap flags after `-b`; defaults to `-a0.001`.
  Examples: `"-g -m0.0005"` (Galerkin, fixed mesh) or `"-a0.01 -g"`
  (Galerkin, automatic refinement).
- `--threads N` sets `OMP_NUM_THREADS=N` for FasterCap only.
- `--tmpdir DIR` puts FasterCap's out-of-core files in `DIR` instead of
  `$TMPDIR` (default `/tmp`).
- `--skip-done` skips files whose log already holds the same command with
  exit code 0, so an interrupted run can be restarted.

## What it does

`run_fastercap_conversion.py` calls
`converters/fastercap/src/Universal2FasterCap.py` with the
input folder, output folder, heights reference, and mode you provide,
then reports how many files were generated and where they landed.

`run_fastercap.py` resolves the FasterCap executable, runs it
against each matched `.lst` file (or the single file given), writes a
`.log` file alongside each one with the command, exit code, stdout, and
stderr, and reports a pass/fail summary across all files.