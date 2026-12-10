#!/usr/bin/python
import os

import fastercap_panel_io as panel_io
from c25d_domain import length_unit_scale_factor
from pex25d_cells import (
    RectilinearModel, _warn, conductor_names, merge_cells, polygon_rectangles,
)

# Rectilinear PEX25D -> FasterCap writer. The model (cells, precedence, faces)
# is in common/src/pex25d_cells.py; this writes its faces as FasterCap panels:
#   - C records per (conductor, outside permittivity), joined with '+'
#   - D records per (axis, permittivity on the + side, on the - side), with
#     the reference point beyond the whole model along +axis, which puts it
#     on the outperm side of every panel in the file
# Coordinates: FasterCap X = PEX25D x, Y = PEX25D z (vertical), Z = PEX25D y.


def _write_quads(path, title, panel_name, quads, um):
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"* {title}\n")
        f.write(f"* {len(quads)} panel(s)\n\n")
        for quad in quads:
            coords = "     ".join(" ".join(repr(um(c)) for c in p) for p in quad)
            f.write(f"Q {panel_name}  {coords}\n")


def convert_scene_rectilinear(scene, output_dir, pattern_name, field_margin=8.0,
                              exclude_layers=()):
    # Write <pattern_name>.lst and its panel files into output_dir.
    # Returns (lst_path, statistics dict)
    model = RectilinearModel(scene, field_margin, exclude_layers)
    to_grid = model.to_grid
    um = to_grid.um
    epsilon_scale = length_unit_scale_factor(scene)

    def scaled(epsilon):
        return round(epsilon * epsilon_scale, 14)

    faces = model.collect_faces()

    currentpath = os.path.normpath(os.path.abspath(output_dir))
    for sub in ("Wires", "Dielectrics"):
        os.makedirs(os.path.join(currentpath, sub), exist_ok=True)

    # merge, then group by file: D per (axis, outperm, inperm), C per (label, eps)
    d_files, c_files = {}, {}
    for (kind, key, axis, plane), cells in faces.items():
        quads = [model.quad(axis, plane, *r) for r in merge_cells(cells)]
        if kind == "D":
            d_files.setdefault((axis,) + key, []).extend(quads)
        else:
            c_files.setdefault(key, []).extend(quads)

    names = conductor_names(model)

    # bounds, for the dielectric reference points
    all_x = model.xs
    all_y = model.ys
    span = {"x": (all_x[0], all_x[-1]), "y": (all_y[0], all_y[-1]), "z": (model.zs[0], model.zs[-1])}
    centre = {a: (lo + hi) / 2 for a, (lo, hi) in span.items()}
    one = to_grid(1.0) if to_grid(1.0) > 0 else 1

    lst_path = os.path.join(currentpath, f"{pattern_name}.lst")
    stats = {"conductors": 0, "conductor_panels": 0, "dielectric_panels": 0,
             "cells": (model.nx, model.ny, len(model.zs) - 1)}
    with open(lst_path, "w", encoding="utf-8") as lst:
        lst.write(f"* PEX25D pattern: {pattern_name} (rectilinear model)\n")
        f = model.field
        lst.write(f"* field: x {um(f[0])} .. {um(f[2])}, y {um(f[1])} .. {um(f[3])}; "
                  f"background permittivity {model.background}\n")
        lst.write(f"* cells: {model.nx} x {model.ny} x {len(model.zs) - 1}\n\n")

        lst.write("* ------------------------------\n* Conductors\n* ------------------------------\n\n")
        for label in range(1, len(model.conductors) + 1):
            entity = model.entities[label]
            keys = [key for key in c_files if key[0] == label]
            if not keys:
                _warn(f"conductor '{entity.name}' has no surface left (its shapes "
                      "are on excluded layers or entirely inside other conductors) "
                      "and is left out")
                continue
            stats["conductors"] += 1
            members = ", ".join(entity.members) if entity.members else "ground plane"
            lst.write(f"* {names[label]}: net {entity.name} ({members})\n*\n")
            for n, key in enumerate(sorted(keys, key=lambda k: k[1])):
                quads = c_files[key]
                stats["conductor_panels"] += len(quads)
                filename = f"Wires/c_{names[label]}_{n}.txt"
                _write_quads(os.path.join(currentpath, filename),
                             f"conductor {entity.name}, outside permittivity {key[1]}",
                             names[label], quads, um)
                panel_io.insert_conductor_into_pattern_file(
                    currentpath, lst, filename, scaled(key[1]), 0.0, 0.0, 0.0)
                lst.write(" + \n" if n < len(keys) - 1 else "\n\n")

        lst.write("* ------------------------------\n* Dielectric interfaces\n* ------------------------------\n\n")
        for n, key in enumerate(sorted(d_files)):
            axis, outperm, inperm = key
            quads = d_files[key]
            stats["dielectric_panels"] += len(quads)
            filename = f"Dielectrics/d_{n}_{axis}.txt"
            _write_quads(os.path.join(currentpath, filename),
                         f"normal {axis}: permittivity {outperm} on the + side, {inperm} on the - side",
                         f"d{n}", quads, um)
            # outperm lies on the + side of every panel: put the reference point
            # beyond the whole model along +axis.
            ref = dict(centre)
            ref[axis] = span[axis][1] + one
            panel_io.insert_dielectric_into_pattern_file(
                currentpath, lst, filename, scaled(outperm), scaled(inperm),
                0.0, 0.0, 0.0, um(ref["x"]), um(ref["z"]), um(ref["y"]),
                ref_on_inperm_side=False)

    if model.contacts:
        pairs = ", ".join(f"{a}/{b}" for a, b in sorted(model.contacts))
        _warn(f"different conductors touch (short circuit in the input): {pairs}")
    if to_grid.off_grid:
        _warn(f"{to_grid.off_grid} coordinate(s) are off the {scene.grid} grid and were rounded")
    return lst_path, stats
