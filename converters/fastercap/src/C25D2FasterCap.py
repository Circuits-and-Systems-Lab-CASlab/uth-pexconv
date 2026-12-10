#!/usr/bin/python
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "common", "src"))

from C25D_parser import parse_c25d
import fastercap_panel_io as panel_io

# Converts a single PEX25D file into a FasterCap .lst pattern file plus its
# panel geometry files, using C25D_parser.py and fastercap_panel_io.py.
#
# Model:
#   - Inside the domain, the DIELECTRIC_SIMPLE bands and the background are cut
#     into horizontal layers; neighbouring layers with the same permittivity are
#     merged into one.
#   - Between two layers: a horizontal dielectric interface over the domain's
#     XY area, with holes where a conductor box reaches that height.
#   - The stack is closed against the background: side faces at the domain's
#     XY edges for every layer whose permittivity differs from the background,
#     a top face if the top layer differs, and a bottom face if there is no
#     ground plane and the bottom layer differs. The ground plane's bottom and
#     side faces face the background too.
#   - Conductor faces carry the permittivity of the layer next to them; side
#     faces are split at layer boundaries.
#   - Conductors on the same net form one FasterCap conductor, and a conductor
#     on the ground plane's net joins the ground plane.
#
# Coordinates: FasterCap X = PEX25D x, Y = PEX25D z (vertical), Z = PEX25D y.
#
# Two models (--engine):
#   layers       the model above: BOX shapes and DIELECTRIC_SIMPLE only, and a
#                DOMAIN_BOX or DOMAIN_MARGIN
#   rectilinear  pex25d_rectilinear.py: any Manhattan geometry, POLYGON shapes,
#                DIELECTRIC_CONFORMAL films, and a default field margin when
#                the file has no domain (see that module)
#   auto         (default) rectilinear when the file has POLYGON shapes or
#                DIELECTRIC_CONFORMAL films, layers otherwise
#
# KT-NOTE: NOT YET SUPPORTED, raises NotImplementedError:
#   - DIELECTRIC_SIDEWALL (parser; not part of PEX25D 1.0)
#   - non-Manhattan POLYGON shapes (rectilinear model)
#   - More than one GROUND_PLANE

FACE_SAMPLE_OFFSET = 1e-4
# Two heights closer than this are the same height.
Z_TOL = 1e-9
# Two permittivities closer than this are the same material.
EPS_TOL = 1e-12

# FasterCap expects panel coordinates in meters and treats the permittivity
# value in each D/C record as a relative permittivity scaled by that same
# meters assumption.
# The geometry is in whatever LENGTH unit the file declares (um/nm/m),
# so every permittivity value written must be scaled by the corresponding
# length-to-meters factor to get a correct capacitance result.
from c25d_domain import LENGTH_UNIT_TO_METERS, length_unit_scale_factor, resolve_domain_box as _resolve_domain_box


def _epsilon_scale_factor(scene):
    return length_unit_scale_factor(scene)


def resolve_domain_box(scene):
    return _resolve_domain_box(scene)


def _scaled(epsilon, epsilon_scale):
    return round(epsilon * epsilon_scale, 14)


# ----------------------------------------------------------------- layers

def dielectric_layers(scene, domain_box):
    # Horizontal layers of the domain, bottom-up: (zlow, zhigh, permittivity).
    # The domain's Z range is cut at every DIELECTRIC_SIMPLE boundary inside it.
    # Each piece takes the permittivity the scene gives at its middle (the
    # background where no band covers it), and neighbouring pieces with the same
    # permittivity are merged.
    llz, urz = domain_box[2], domain_box[5]
    cuts = {round(llz, 9), round(urz, 9)}
    for dielectric in scene.dielectrics:
        if dielectric.kind == "SIMPLE":
            for z in (dielectric.zlow, dielectric.zhigh):
                if llz < z < urz:
                    cuts.add(round(z, 9))
    cuts = sorted(cuts)

    layers = []
    for zlow, zhigh in zip(cuts, cuts[1:]):
        epsilon = scene.epsilon_at(0.0, 0.0, (zlow + zhigh) / 2)
        if layers and abs(layers[-1][2] - epsilon) <= EPS_TOL:
            layers[-1][1] = zhigh
        else:
            layers.append([zlow, zhigh, epsilon])
    return [tuple(layer) for layer in layers]


def _subtract_rectangles(rectangle, holes):
    # Axis-aligned rectangle (x0, y0, x1, y1) minus the holes, as
    # non-overlapping rectangles. Cut lines run along every hole edge; the cells
    # of each row that no hole covers are merged into one rectangle
    x0, y0, x1, y1 = rectangle
    clipped = []
    for hx0, hy0, hx1, hy1 in holes:
        cx0, cy0, cx1, cy1 = max(x0, hx0), max(y0, hy0), min(x1, hx1), min(y1, hy1)
        if cx1 > cx0 and cy1 > cy0:
            clipped.append((cx0, cy0, cx1, cy1))
    if not clipped:
        return [rectangle]

    xs = sorted({x0, x1} | {h[0] for h in clipped} | {h[2] for h in clipped})
    ys = sorted({y0, y1} | {h[1] for h in clipped} | {h[3] for h in clipped})
    result = []
    for ya, yb in zip(ys, ys[1:]):
        row_start = None
        for xa, xb in zip(xs, xs[1:]):
            mx, my = (xa + xb) / 2, (ya + yb) / 2
            covered = any(h[0] < mx < h[2] and h[1] < my < h[3] for h in clipped)
            if not covered and row_start is None:
                row_start = xa
            elif covered and row_start is not None:
                result.append((row_start, ya, xa, yb))
                row_start = None
        if row_start is not None:
            result.append((row_start, ya, xs[-1], yb))
    return result


def _footprints_at(scene, z):
    # XY boxes (x0, y0, x1, y1) of the conductor shapes that reach height z,
    # including shapes whose bottom or top face lies at z
    footprints = []
    for conductor in scene.conductors.values():
        for shape in conductor.shapes:
            layer = scene.layers[shape.layer_name]
            if layer.zlow - Z_TOL <= z <= layer.zhigh + Z_TOL:
                footprints.append((shape.llx, shape.lly, shape.urx, shape.ury))
    return footprints


# ------------------------------------------------------------- conductors

def ground_plane_entries(currentpath, scene, domain_box, epsilon_scale):
    # C records (file, permittivity, offset x/y/z) of the ground plane."""
    if len(scene.ground_planes) != 1:
        raise NotImplementedError(
            f"expected exactly one GROUND_PLANE (found {len(scene.ground_planes)})"
        )
    ground_plane = scene.ground_planes[0]
    llx, lly, llz, urx, ury, urz = domain_box

    # Ground plane spans the full domain XY extent
    width = urx - llx
    thickness = round(ground_plane.zhigh - ground_plane.zlow, 6)
    height = ury - lly
    offset = (llx, ground_plane.zlow, lly)
    # The bottom and the sides face what lies outside the dielectric stack,
    # which is the background, as everywhere else outside the stack.
    outward_epsilon = _scaled(scene.background.permittivity, epsilon_scale)
    top_epsilon = _scaled(
        scene.epsilon_at((llx + urx) / 2, (lly + ury) / 2, ground_plane.zhigh + FACE_SAMPLE_OFFSET),
        epsilon_scale,
    )

    entries = []
    bottom_file = f"Wires/wire_{ground_plane.name}-bottom.txt"
    panel_io.write_wire_bottom_panel(currentpath, bottom_file, ground_plane.name, width, thickness, height)
    entries.append((bottom_file, outward_epsilon) + offset)

    sides_file = f"Wires/wire_{ground_plane.name}-sides.txt"
    panel_io.write_wire_side_panels(currentpath, sides_file, ground_plane.name, width, thickness, height)
    entries.append((sides_file, outward_epsilon) + offset)

    top_file = f"Wires/wire_{ground_plane.name}-top.txt"
    panel_io.write_wire_top_panel(currentpath, top_file, ground_plane.name, width, thickness, height)
    entries.append((top_file, top_epsilon) + offset)
    return entries


def conductor_entries(currentpath, scene, conductor, layers, epsilon_scale):
    # C records of one conductor. Each face gets the permittivity next to it;
    # side faces are split at the layer boundaries the conductor spans
    layer_cuts = sorted({layer[0] for layer in layers} | {layer[1] for layer in layers})
    entries = []
    for index, shape in enumerate(conductor.shapes):
        layer = scene.layers[shape.layer_name]
        width = shape.urx - shape.llx
        thickness = round(layer.zhigh - layer.zlow, 6)
        height = shape.ury - shape.lly
        offset = (shape.llx, layer.zlow, shape.lly)
        cx = (shape.llx + shape.urx) / 2
        cy = (shape.lly + shape.ury) / 2

        base = f"{conductor.shortname}_{shape.layer_name}"
        if len(conductor.shapes) > 1:
            base += f"_{index}"

        bottom_epsilon = _scaled(scene.epsilon_at(cx, cy, layer.zlow - FACE_SAMPLE_OFFSET), epsilon_scale)
        bottom_file = f"Wires/wire_{base}-bottom.txt"
        panel_io.write_wire_bottom_panel(currentpath, bottom_file, base, width, thickness, height)
        entries.append((bottom_file, bottom_epsilon) + offset)

        splits = ([layer.zlow]
                  + [z for z in layer_cuts if layer.zlow + Z_TOL < z < layer.zhigh - Z_TOL]
                  + [layer.zhigh])
        segments = list(zip(splits, splits[1:]))
        for k, (zlow, zhigh) in enumerate(segments):
            suffix = "-sides" if len(segments) == 1 else f"-sides_{k}"
            sides_file = f"Wires/wire_{base}{suffix}.txt"
            panel_io.write_wire_side_panels(currentpath, sides_file, base, width,
                                            round(zhigh - zlow, 6), height)
            side_epsilon = _scaled(
                scene.epsilon_at(shape.urx + FACE_SAMPLE_OFFSET, cy, (zlow + zhigh) / 2),
                epsilon_scale,
            )
            entries.append((sides_file, side_epsilon, shape.llx, zlow, shape.lly))

        top_epsilon = _scaled(scene.epsilon_at(cx, cy, layer.zhigh + FACE_SAMPLE_OFFSET), epsilon_scale)
        top_file = f"Wires/wire_{base}-top.txt"
        panel_io.write_wire_top_panel(currentpath, top_file, base, width, thickness, height)
        entries.append((top_file, top_epsilon) + offset)
    return entries


def write_conductor_group(currentpath, fastercap_file, entries):
    # One FasterCap conductor: C records joined with '+'.
    for i, (file, epsilon, offx, offy, offz) in enumerate(entries):
        panel_io.insert_conductor_into_pattern_file(currentpath, fastercap_file, file, epsilon, offx, offy, offz)
        fastercap_file.write(" + \n" if i < len(entries) - 1 else "\n\n")


# ------------------------------------------------------------ dielectrics

def write_dielectric_interfaces(currentpath, fastercap_file, scene, domain_box, layers, epsilon_scale):
    # Horizontal interfaces between layers, and the bottom/top closure
    # against the background. Returns the number of interfaces written
    llx, lly, llz, urx, ury, urz = domain_box
    background = scene.background.permittivity
    cx, cy = (llx + urx) / 2, (lly + ury) / 2

    # (z, permittivity below, permittivity above, thickness of a layer next to z)
    boundaries = []
    if not scene.ground_planes:
        boundaries.append((llz, background, layers[0][2], layers[0][1] - layers[0][0]))
    for below, above in zip(layers, layers[1:]):
        boundaries.append((below[1], below[2], above[2], above[1] - above[0]))
    boundaries.append((urz, layers[-1][2], background, layers[-1][1] - layers[-1][0]))

    count = 0
    for z, epsilon_below, epsilon_above, thickness in boundaries:
        if abs(epsilon_below - epsilon_above) <= EPS_TOL:
            continue
        rectangles = _subtract_rectangles((llx, lly, urx, ury), _footprints_at(scene, z))
        if not rectangles:
            continue
        name = f"interface_{count}"
        filename = f"Dielectrics/{name}.txt"
        panel_io.write_horizontal_panels(currentpath, filename, name, rectangles, z)
        # The reference point lies above the plane, on the side of the layer
        # above, which is the outperm side.
        panel_io.insert_dielectric_into_pattern_file(
            currentpath, fastercap_file, filename,
            _scaled(epsilon_above, epsilon_scale), _scaled(epsilon_below, epsilon_scale),
            0.0, 0.0, 0.0, cx, z + thickness / 2, cy, ref_on_inperm_side=False,
        )
        count += 1
    return count


def write_dielectric_sides(currentpath, fastercap_file, scene, domain_box, layers, epsilon_scale):
    # Side faces closing each non-background layer at the domain's XY edges.
    # Returns the number of layers closed
    llx, lly, llz, urx, ury, urz = domain_box
    background = scene.background.permittivity
    cx, cy = (llx + urx) / 2, (lly + ury) / 2

    count = 0
    for k, (zlow, zhigh, epsilon) in enumerate(layers):
        if abs(epsilon - background) <= EPS_TOL:
            continue
        name = f"layer_{k}"
        filename = f"Dielectrics/{name}-sides.txt"
        panel_io.write_dielectric_side_panels(currentpath, filename, name,
                                              urx - llx, round(zhigh - zlow, 6), ury - lly)
        # The reference point is the layer's centre, inside all four faces,
        # so it lies on the inperm (layer) side of each.
        panel_io.insert_dielectric_into_pattern_file(
            currentpath, fastercap_file, filename,
            _scaled(background, epsilon_scale), _scaled(epsilon, epsilon_scale),
            llx, zlow, lly, cx, (zlow + zhigh) / 2, cy, ref_on_inperm_side=True,
        )
        count += 1
    return count


# ------------------------------------------------------------------- main

ENGINES = ("auto", "layers", "rectilinear")


def choose_engine(scene, engine="auto", exclude_layers=()):
    if engine not in ENGINES:
        raise ValueError(f"unknown engine '{engine}' - expected one of {', '.join(ENGINES)}")
    if exclude_layers and engine == "layers":
        raise ValueError("--exclude-layers needs the rectilinear model (--engine rectilinear or auto)")
    if engine != "auto":
        return engine
    if exclude_layers or scene.has_polygons() or scene.has_conformal_dielectrics():
        return "rectilinear"
    return "layers"


def convert_c25d_to_fastercap(c25d_path, output_dir, engine="auto", field_margin=8.0,
                              exclude_layers=()):
    scene = parse_c25d(c25d_path)
    engine = choose_engine(scene, engine, exclude_layers)
    if engine == "rectilinear":
        from pex25d_rectilinear import convert_scene_rectilinear
        pattern_name = os.path.splitext(os.path.basename(c25d_path))[0]
        lst_path, stats = convert_scene_rectilinear(scene, output_dir, pattern_name, field_margin,
                                                    exclude_layers)
        nx, ny, nz = stats["cells"]
        print(f"rectilinear model: {nx}x{ny}x{nz} cells, {stats['conductors']} conductors, "
              f"{stats['conductor_panels']} conductor and "
              f"{stats['dielectric_panels']} dielectric panels")
        return lst_path

    if scene.has_polygons() or scene.has_conformal_dielectrics():
        raise NotImplementedError(
            "the layers model handles BOX shapes and DIELECTRIC_SIMPLE only - "
            "use --engine rectilinear (or auto) for POLYGON shapes and "
            "DIELECTRIC_CONFORMAL films")
    domain_box = resolve_domain_box(scene)
    epsilon_scale = _epsilon_scale_factor(scene)
    layers = dielectric_layers(scene, domain_box)

    currentpath = os.path.normpath(os.path.abspath(output_dir))
    if not os.path.exists(os.path.join(currentpath, "Wires")):
        os.makedirs(os.path.join(currentpath, "Wires"))
    if not os.path.exists(os.path.join(currentpath, "Dielectrics")):
        os.makedirs(os.path.join(currentpath, "Dielectrics"))

    pattern_name = os.path.splitext(os.path.basename(c25d_path))[0]
    lst_path = os.path.join(currentpath, f"{pattern_name}.lst")

    # Conductors grouped by net, in file order.
    groups = {}
    for conductor in scene.conductors.values():
        groups.setdefault(conductor.net, []).extend(
            conductor_entries(currentpath, scene, conductor, layers, epsilon_scale)
        )

    with open(lst_path, "w+") as fastercap_file:
        fastercap_file.write(f"* PEX25D pattern: {pattern_name}\n")
        fastercap_file.write("* ------------------------------\n\n")

        if scene.ground_planes:
            fastercap_file.write("* ------------------------------\n")
            fastercap_file.write("* Ground plane\n")
            fastercap_file.write("* ------------------------------\n\n")
            entries = ground_plane_entries(currentpath, scene, domain_box, epsilon_scale)
            ground_net = scene.ground_planes[0].name
            # A conductor on the ground plane's net is part of the ground.
            entries += groups.pop(ground_net, [])
            fastercap_file.write(f"* {ground_net} (ground plane)\n*\n")
            write_conductor_group(currentpath, fastercap_file, entries)

        fastercap_file.write("* ------------------------------\n")
        fastercap_file.write("* Conductors\n")
        fastercap_file.write("* ------------------------------\n\n")
        for net, entries in groups.items():
            fastercap_file.write(f"* {net}\n*\n")
            write_conductor_group(currentpath, fastercap_file, entries)

        fastercap_file.write("* ------------------------------\n")
        fastercap_file.write("* Dielectric interfaces\n")
        fastercap_file.write("* ------------------------------\n\n")
        write_dielectric_interfaces(currentpath, fastercap_file, scene, domain_box, layers, epsilon_scale)
        write_dielectric_sides(currentpath, fastercap_file, scene, domain_box, layers, epsilon_scale)

    return lst_path


def main(argv):
    syntax = ("python3 C25D2FasterCap.py [--engine auto|layers|rectilinear] "
              "[--field-margin <um>] [--exclude-layers <layer>,<layer>...] "
              "<pex25d_file> <output_dir>")
    engine, field_margin, exclude_layers = "auto", 8.0, ()
    positional = []
    args = list(argv[1:])
    while args:
        arg = args.pop(0)
        if arg in ("--engine", "--field-margin", "--exclude-layers"):
            if not args:
                print(f"ERROR! {arg} needs a value!")
                print("Re-run with: " + syntax)
                sys.exit(-2)
            value = args.pop(0)
            if arg == "--engine":
                if value not in ENGINES:
                    print(f"ERROR! Unknown engine '{value}', expected one of {', '.join(ENGINES)}")
                    sys.exit(-2)
                engine = value
            elif arg == "--exclude-layers":
                exclude_layers = tuple(v for v in value.split(",") if v)
            else:
                try:
                    field_margin = float(value)
                except ValueError:
                    print(f"ERROR! --field-margin needs a number, got '{value}'")
                    sys.exit(-2)
        else:
            positional.append(arg)
    if len(positional) != 2:
        print("ERROR! Wrong number of arguments!")
        print("Re-run with: " + syntax)
        sys.exit(-2)

    c25d_path, output_dir = positional

    if not os.path.exists(c25d_path):
        print("ERROR! Specified PEX25D file path does not exist!")
        print("Re-run with: " + syntax)
        sys.exit(-2)

    if not os.path.exists(output_dir):
        os.makedirs(output_dir)
        print(f"Folder '{output_dir}' created successfully.")

    try:
        lst_path = convert_c25d_to_fastercap(c25d_path, output_dir, engine, field_margin,
                                             exclude_layers)
    except ValueError as exc:
        print(f"ERROR! {exc}")
        sys.exit(-2)
    print(f"Wrote {lst_path}")


if __name__ == "__main__":
    main(sys.argv[0:])
