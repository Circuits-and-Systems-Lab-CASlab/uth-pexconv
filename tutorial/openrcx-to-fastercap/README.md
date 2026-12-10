# Tutorial: OpenRCX patterns → FasterCap

This tutorial walks through the full flow, from a process stack to capacitance
values:

1. **Generate** wire patterns with OpenRCX (OpenROAD's `gen_solver_patterns`).
   The patterns are written in OpenRCX's Universal Format.
2. **Convert** the patterns to FasterCap input files with
   `converters/fastercap/src/Universal2FasterCap.py`.
3. **Run** FasterCap on one pattern, then on all of them.
4. **Read** the capacitance matrix: total and coupling capacitance of the
   victim wire.

An optional last step converts a PEX25D file (e.g. a standard cell exported by
klayout-pex) with `converters/fastercap/src/C25D2FasterCap.py`.

All commands are run from a bash shell. Everything the tutorial generates goes
into `tutorial/openrcx-to-fastercap/work/`, which git ignores.

## 0. Prerequisites

- **Python 3** (standard library only).
- **The OpenROAD submodule**, which holds the example process file:
  ```bash
  git submodule update --init --recursive
  ```
- **An OpenROAD binary.** Build the submodule (see OpenROAD's build
  instructions) or use an existing installation; any recent OpenROAD with the
  `gen_solver_patterns` command works.
- **A FasterCap executable.** We use the
  [iic-jku FasterCap fork](https://github.com/iic-jku/FasterCap) (6.4.0),
  built as a console program without the GUI. It expects its
  [LinAlgebra](https://github.com/iic-jku/LinAlgebra) and
  [Geometry](https://github.com/iic-jku/Geometry) repositories next to it, and
  needs OpenBLAS and wxWidgets (base libraries only):
  ```bash
  mkdir fastercap-iic && cd fastercap-iic
  git clone https://github.com/iic-jku/FasterCap.git
  git clone https://github.com/iic-jku/LinAlgebra.git
  git clone https://github.com/iic-jku/Geometry.git
  cmake -S FasterCap -B build -DCMAKE_BUILD_TYPE=Release -DFASTFIELDSOLVERS_HEADLESS=ON -DBLA_VENDOR=OpenBLAS
  cmake --build build -j 8
  ```
  The result is `build/FasterCap`. If OpenBLAS or wxWidgets are not installed
  system-wide, install them in a conda environment (`conda create -p <env> -c
  conda-forge openblas wxwidgets`) and add
  `-DBLAS_ROOT=<env> -DCMAKE_PREFIX_PATH=<env> -DwxWidgets_CONFIG_EXECUTABLE=<env>/bin/wx-config`
  to the first `cmake` command.

Set these once per shell; the rest of the tutorial uses them:

```bash
REPO=/path/to/uth-pexconv                  # this repository
OPENROAD=/path/to/openroad                 # OpenROAD binary
FASTERCAP=/path/to/fastercap-iic/build/FasterCap
WORK=$REPO/tutorial/openrcx-to-fastercap/work
mkdir -p "$WORK"
```

## 1. Generate the wire patterns

`gen_solver_patterns` writes into the **current directory**, so run it from the
work folder:

```bash
cd "$WORK"
"$OPENROAD" -exit "$REPO/external/openroad-patterns/run_gen_patterns.tcl"
```

The wrapper uses the example process file in the submodule
(`external/openroad/src/rcx/test/rcx_v2/FasterCapModel/data/process`, process
name `TYP`) and `-wire_cnt 5`. See
[external/openroad-patterns/README.md](../../external/openroad-patterns/README.md)
for the options.

The patterns land in `$WORK/TYP/`, one `wires` file per pattern:

```
TYP/<Class>/<pattern>/W<w>_W<w>/S<s>_S<s>_L<len>/wires
```

- **`<Class>`** is the pattern type followed by a number: `Over…` (a wire
  layer over a lower layer or the substrate), `Under…` (under an upper layer),
  `OverUnder…` (between the two) and `UnderDiag…` (with a diagonal wire above).
  The number selects how many wires are drawn on the victim layer.
- **`<pattern>`** names the layers: `M3oM1` is M3 over M1, `M1uM3` is M1 under
  M3, `M2oM1uM3` is M2 over M1 and under M3. `M0` is the substrate.
- **`W…` / `S…`** are the wire width and spacing (µm); `L` is the length
  multiplier.

Look at one pattern:

```bash
find "$WORK/TYP" -name wires | head
ls "$WORK/TYP"
cat "$(find "$WORK/TYP" -path '*/Over*' -name wires | head -1)"
```

A `wires` file lists the `GROUND_PLANE`, the `DIELECTRIC` layers (heights and
permittivities), the `WIRE`s (cross-section corners and `LENGTH`) and the
simulation window (`WINDOW_BBOX`, `SIM_WIN_EXT`). The wire with
**`VOLTAGE 1`** is the **victim**: the wire whose capacitance the pattern is
made for. The format is described in
[docs/Universal_Format_Documentation.pdf](../../docs/Universal_Format_Documentation.pdf).

**Your own process stack.** To generate patterns for another technology, call
`gen_solver_patterns` with your process file, for example:

```tcl
gen_solver_patterns -process_file my.process -process_name TYP -version 1 \
  -wire_cnt 3 -len 10 -w_list "1" -s_list "1.0 1.5 2.0 3 5" \
  -over_dist 4 -under_dist 4
```

`-w_list` and `-s_list` are multiples of each layer's minimum width and
spacing.

## 2. Convert the patterns to FasterCap input files

```bash
cd "$REPO"
python3 examples/fastercap-conversion/run_fastercap_conversion.py "$WORK/TYP" standard 3D "$WORK/fastercap"
```

- `standard` keeps the heights as written in the pattern files.
- `3D` writes the full 3D geometry (wires of finite length).
- **Give the output folder as an absolute path** (as above). The `.lst` files
  refer to their panel files through the output path, and FasterCap is run
  from each pattern's folder, so a relative path would not resolve.

The output mirrors the pattern tree:

```
fastercap/<Class>/<pattern>/W…/S…/wires.lst   one per pattern
fastercap/Wires/                               conductor panel files
fastercap/Dielectrics/                         dielectric panel files
```

`wires.lst` is the FasterCap input. Each `C` line is one face group of a
conductor with the permittivity in front of it; each `D` line is a dielectric
interface (permittivity on both sides and a reference point). Every surface is
written once: interfaces between dielectric layers, the window walls, and the
conductor faces split at the dielectric heights. The window reaches at least
0.2 µm past both ends of every wire, so wire ends sit in oxide, not vacuum.

## 3. Run FasterCap

### One pattern

```bash
LST=$(find "$WORK/fastercap" -path '*/Over*' -name wires.lst | head -1)
cd "$(dirname "$LST")"
"$FASTERCAP" -b -g -m0.0005 wires.lst
```

- `-b` runs FasterCap without its GUI.
- `-g` uses the Galerkin scheme.
- `-m0.0005` sets a fixed mesh refinement: smaller is finer, slower and more
  accurate. A fixed mesh gives every pattern the same discretisation, which
  keeps results comparable across patterns.
- Instead of `-m`, `-a<tol>` (e.g. `-a0.01`) refines automatically until the
  matrix changes by less than `tol` between iterations.

A pattern takes from a few seconds to a few minutes, depending on its size and
the mesh.

### All patterns

```bash
cd "$REPO"
python3 examples/fastercap-conversion/run_fastercap.py "$FASTERCAP" "$WORK/fastercap" \
  --fc-args "-g -m0.0005" --threads 4 --skip-done
```

- Each `wires.lst` gets a `wires.log` next to it with the command, the exit
  code and FasterCap's output.
- `--threads N` caps FasterCap's OpenMP threads.
- `--skip-done` skips patterns whose log already holds the same command with
  exit code 0, so an interrupted run can be restarted.
- `--tmpdir DIR` puts FasterCap's out-of-core files in `DIR` instead of `/tmp`;
  useful for large patterns.

To run only some patterns, give a subfolder instead, e.g.
one class folder under `"$WORK/fastercap"`.

## 4. Read the results

FasterCap prints the capacitance matrix at the end of its output (in the log,
after `Capacitance matrix is:`). With `-a`, it prints one matrix per
refinement iteration; the last one is the result.

```bash
grep -A6 'Capacitance matrix' "$(dirname "$LST")/wires.log" | tail -7
```

An example, from an `Over3` pattern (three M5 wires over the substrate) of
another process stack:

```
Capacitance matrix is:
Dimension 4 x 4
g1_wire_M0_w0  4.02851e-16 -6.26227e-17 -4.89335e-17 -6.26366e-17
g2_wire_M5_w1  -6.14953e-17 2.3018e-16 -8.5092e-17 -2.70623e-17
g3_wire_M5_w2  -4.72709e-17 -8.47188e-17 2.61344e-16 -8.46512e-17
g4_wire_M5_w3  -6.11675e-17 -2.69992e-17 -8.50207e-17 2.30268e-16
```

- Rows and columns are the conductors, in the same order: `M0_w0` is the
  ground plane, `M5_w1`…`M5_w3` the wires. Values are in farads.
- The victim is the wire with `VOLTAGE 1` in the pattern file; here `M5_w2`
  (row 3).
- **Total capacitance** of the victim: the diagonal entry, 2.613e-16 F
  (0.261 fF).
- **Coupling capacitance** between the victim and another conductor: minus the
  off-diagonal entry, e.g. victim–`M5_w1` = 8.47e-17 F, victim–ground =
  4.73e-17 F. FasterCap's matrix is not exactly symmetric; average `C(i,j)` and
  `C(j,i)` when you need one value.
- **Capacitance to infinity.** FasterCap solves in open space, so a row does
  not sum to zero: the remainder (here 2.613e-16 − 0.473e-16 − 0.847e-16 −
  0.847e-16 = 0.447e-16 F) is the capacitance to "infinity", i.e. to
  everything outside the simulated conductors. Keep it in mind when you
  compare with a solver that uses a closed box, whose rows sum to about zero.

**Checking accuracy.** Run the same pattern with a finer mesh (e.g.
`-m0.0002`, `-m0.0001`) and check that the victim's values settle. Wide wires
and wide spacings need a finer mesh than narrow ones.

## 5. Optional: PEX25D files (e.g. standard cells)

`C25D2FasterCap.py` converts one PEX25D file into a FasterCap `.lst` and its
panel files. The repository includes the same kind of OpenRCX pattern in
PEX25D form:

```bash
cd "$REPO"
python3 converters/fastercap/src/C25D2FasterCap.py \
  converters/common/tests/fixtures/pex25d/openrcx_over_m1om0.pex25d "$WORK/pex25d_over_m1om0"
```

The script prints the path of the `.lst` it wrote; run FasterCap on it from
its folder as in step 3 (for standard cells we use `-a0.01 -g`).

Options:

- `--engine auto|layers|rectilinear`: `layers` handles `BOX` shapes and
  `DIELECTRIC_SIMPLE` stacks; `rectilinear` also handles `POLYGON` shapes and
  `DIELECTRIC_CONFORMAL` films. `auto` (the default) picks the one the file
  needs.
- `--field-margin <um>`: domain margin when the file has none (rectilinear,
  default 8 µm).
- `--exclude-layers a,b`: leaves out the listed layers (rectilinear).