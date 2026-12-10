# UTH-pexconv

Converters and tooling bridging parasitic-extraction pattern formats
(OpenRCX's Universal Format, and the PEX25D format, formerly the
[C25D draft](https://github.com/iic-jku/klayout-pex/issues/184))
to multiple field solver back-ends (FasterCap, and others planned).
Developed as part of the ODE4EC-AMS and ODE4EC-DIG projects.

## Conversion flow

```mermaid
flowchart LR
    subgraph wires ["Wire patterns"]
        A["OpenROAD / OpenRCX<br/>gen_solver_patterns"] --> B["Universal Format<br/>wires files"]
        B --> C["<b>Universal2FasterCap.py</b>"]
    end
    subgraph cells ["Layouts, e.g. standard cells"]
        D["klayout-pex"] --> E["PEX25D file"]
        E --> F["<b>C25D2FasterCap.py</b>"]
    end
    C --> G["FasterCap input<br/>.lst + panel files"]
    F --> G
    G --> H["FasterCap"]
    H --> I["Capacitance matrix<br/>total and coupling capacitance"]

    classDef ours fill:#dbeafe,stroke:#1d4ed8,color:#0b1f4d
    class C,F ours
```

The two converters in this repository are highlighted: they turn the
pattern and layout formats into FasterCap input files.

## Tutorial

[OpenRCX patterns → FasterCap](tutorial/openrcx-to-fastercap/README.md):
generate wire patterns with OpenRCX, convert them to FasterCap input files,
run FasterCap and read the capacitance matrix.

## Status

Code under development. Interfaces and supported features may change.
The parser (`converters/common/src/C25D_parser.py`) reads PEX25D 1.0 files. It covers `GROUND_PLANE`,
`METAL`, `VIA ... CONNECTS`, `DIELECTRIC_SIMPLE ... BETWEEN`,
`DIELECTRIC_CONFORMAL`, `DIELECTRIC_BACKGROUND`, `CONDUCTOR` with `BOX` and
`POLYGON` shapes, and `DOMAIN_MARGIN`/`DOMAIN_BOX`.

`C25D2FasterCap.py` has two models (`--engine`):

- `layers` converts scenes with `BOX` shapes and a `DIELECTRIC_SIMPLE` stack: the
  stack is cut into horizontal layers, with a dielectric interface between
  layers of different permittivity (with holes where conductors cross it), side
  faces closing each layer against the background at the domain edge, and
  conductor faces split per layer. Conductors on one net form one conductor; a
  conductor on the ground plane's net joins the ground plane.
- `rectilinear` (`pex25d_rectilinear.py`) also handles `POLYGON` shapes
  (Manhattan only), `DIELECTRIC_CONFORMAL` films and files without a domain,
  and can leave out layers (`--exclude-layers`).

`auto`, the default, picks the model the file needs.
`DIELECTRIC_SIDEWALL` is not yet supported.

`Universal2FasterCap.py` converts OpenRCX Universal Format patterns (2D or 3D).

## Repository structure

```
UTH-pexconv/
├── converters/                 Format converters: Universal Format & PEX25D to field solver backends
│   ├── common/                 Shared code: PEX25D parser, domain resolution, tests
│   └── fastercap/              Universal-to-FasterCap and PEX25D-to-FasterCap converters, tests
├── docs/                       Universal Format documentation
├── examples/
│   └── fastercap-conversion/   Conversion + FasterCap run scripts
├── external/
│   ├── openroad/               OpenROAD (git submodule)
│   └── openroad-patterns/      Wrapper around OpenROAD's gen_solver_patterns,
│                               using this repo's paths instead of OpenROAD's own
├── tutorial/
│   └── openrcx-to-fastercap/   Step-by-step: OpenRCX patterns → FasterCap → capacitances
├── .gitignore
├── .gitmodules
├── LICENSE
└── README.md
```

## Testing

The parser and both converters have pytest suites. From the repository root:

```bash
python3 -m pytest converters/common/tests converters/fastercap/tests
```

See [converters/fastercap/tests/README.md](converters/fastercap/tests/README.md)
for what each suite checks and how to regenerate the golden files.

## Funding acknowledgement

This work is developed by the [University of Thessaly](https://www.uth.gr/en)'s [Circuits and
Systems (CAS) Lab](https://caslab.e-ce.uth.gr/), as part of the
**ODE4EC-AMS** project and the **ODE4EC-DIG** project, funded through the [Chips Joint Undertaking (Chips JU)](https://www.chips-ju.europa.eu/).

<p align="center">
  <img src="https://caslab.e-ce.uth.gr/img/logo/logo_new.png" alt="CASLab logo" height="80">
  <img src="https://www.uth.gr/sites/default/files/contents/logos/UTH-logo-english.png" alt="University of Thessaly logo" height="80">
  <img src="https://ode4ec.eu/img/ode4ec-logo.svg" alt="ODE4EC" height="80">
</p>

## Acknowledgements

Field solver pattern generation builds on
[OpenROAD](https://github.com/The-OpenROAD-Project/OpenROAD) and OpenRCX.