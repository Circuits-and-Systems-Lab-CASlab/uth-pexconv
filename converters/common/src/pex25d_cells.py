#!/usr/bin/python
import os
import re
import sys


# pex25d_cells.py - the rectilinear cell model of a PEX25D scene, shared by
# the FasterCap (fastercap/src/pex25d_rectilinear.py) and Raphael
# (raphael/src/C25D2Raphael.py) writers.
#
# The scene is cut into cells: in z at every boundary of every solid, in x and
# y at every edge of every solid. Each cell gets one label by the PEX25D
# occupancy rule:
#   1. conductors win over all dielectrics: the ground plane first, then the
#      nets in the order they first appear in the file
#   2. dielectrics by ascending wrap depth (ties: file order), so the
#      innermost conformal film wins over the band it sits in
#   3. the background everywhere else, also outside the field
# A panel goes wherever two neighbouring cells differ:
#   - conductor / dielectric or background: a C panel with the permittivity
#     outside the conductor
#   - dielectric / dielectric or background with different permittivities:
#     a D panel; two materials of the same permittivity get no panel
#   - two cells of the same conductor (same net): nothing
#   - two different conductors that touch (a short, e.g. a contact landing on
#     the ground plane): side faces of both, and the bottom face of the upper
#     one; each sees the dielectric the other conductor displaces (as if it
#     were not there), e.g. the band above the ground plane; a warning names
#     them
# Adjacent faces of the same kind on the same plane are merged into
# rectangles.
#
# Solids:
#   - GROUND_PLANE: the field, between its Z_OFFSETS
#   - conductor shapes: BOX and Manhattan POLYGON (with holes), between the
#     layer's z range; a non-Manhattan polygon raises NotImplementedError
#   - DIELECTRIC_SIMPLE: the field, between its resolved z range
#   - DIELECTRIC_CONFORMAL, with root = the conductive profile at the bottom
#     of the WRAPS chain, lateral/over = the sums along the chain:
#       the union of all conductor shapes on the root layer (the field for
#       the ground plane), grown by lateral and cut to the field, from the
#       root's bottom to the root's top + over; and, when THICKNESS_ON_FIELD
#       is not zero, the rest of the field, from the root's bottom to the
#       root's bottom + THICKNESS_ON_FIELD
#
# Field (the lateral extent of the ground plane and of the bands):
#   - DOMAIN_BOX: its x/y extent
#   - DOMAIN_MARGIN: the bounding box of the conductor shapes, each grown by
#     the lateral reach of the conformal films without THICKNESS_ON_FIELD on
#     its layer, plus the X/Y margin
#   - neither: that bounding box plus field_margin
#   The z extent of the domain is not used: every solid keeps its own height,
#   and the background surrounds the stack.
#
# Grouping: conductors of one net form one FasterCap conductor; a conductor
# on net FLOATING is its own conductor, named after its shortname; a conductor
# on the ground plane's net is part of the ground plane.
#
# Coordinates: FasterCap X = PEX25D x, Y = PEX25D z (vertical), Z = PEX25D y.
# Computation is in integer grid units (UNITS ... GRID), so there are no
# floating-point slivers.

FLOATING_NET = "FLOATING"
BACKGROUND = 0
# Two permittivities closer than this are the same material.
EPS_TOL = 1e-12


def _warn(message):
    print(f"WARNING: {message}", file=sys.stderr)


class _Grid:
    def __init__(self, grid):
        if not grid or grid <= 0:
            raise NotImplementedError("the rectilinear model needs UNITS ... GRID <value> > 0")
        self.grid = grid
        self.off_grid = 0

    def __call__(self, value):
        n = round(value / self.grid)
        if abs(value / self.grid - n) > 1e-6:
            self.off_grid += 1
        return int(n)

    def um(self, n):
        return float("%.12g" % (n * self.grid))


# ------------------------------------------------------------------ shapes

def polygon_rectangles(ring_list):
    # Non-overlapping rectangles (x0, y0, x1, y1) covering a Manhattan
    # polygon given as rings (outer and holes, integer vertices), even-odd.
    horizontal = []
    xs = set()
    for ring in ring_list:
        for k, (x0, y0) in enumerate(ring):
            x1, y1 = ring[(k + 1) % len(ring)]
            xs.add(x0)
            if y0 == y1 and x0 != x1:
                horizontal.append((y0, min(x0, x1), max(x0, x1)))
    xs = sorted(xs)
    rectangles = []
    open_runs = {}  # (y0, y1) -> x where it started
    for xa, xb in zip(xs, xs[1:]):
        ys = sorted(y for y, ea, eb in horizontal if ea <= xa and xb <= eb)
        intervals = set()
        for y0, y1 in zip(ys[0::2], ys[1::2]):
            if y1 > y0:
                intervals.add((y0, y1))
        for interval in list(open_runs):
            if interval not in intervals:
                rectangles.append((open_runs.pop(interval), interval[0], xa, interval[1]))
        for interval in intervals:
            open_runs.setdefault(interval, xa)
    for interval, start in open_runs.items():
        rectangles.append((start, interval[0], xs[-1], interval[1]))
    return rectangles


def shape_rectangles(shape, conductor, to_grid):
    if shape.kind == "BOX":
        box = (to_grid(shape.llx), to_grid(shape.lly), to_grid(shape.urx), to_grid(shape.ury))
        if box[2] <= box[0] or box[3] <= box[1]:
            return []
        return [box]
    edge = shape.non_manhattan_edge()
    if edge is not None:
        raise NotImplementedError(
            f"POLYGON of conductor '{conductor.shortname}' on layer "
            f"'{shape.layer_name}' has a non-Manhattan edge {edge[0]} -> {edge[1]}; "
            "the rectilinear model supports axis-parallel polygons only")
    rings = [[(to_grid(x), to_grid(y)) for x, y in ring] for ring in shape.rings()]
    return polygon_rectangles(rings)


def _clip(rect, box):
    x0, y0 = max(rect[0], box[0]), max(rect[1], box[1])
    x1, y1 = min(rect[2], box[2]), min(rect[3], box[3])
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1, y1)


def _grow(rect, d):
    return (rect[0] - d, rect[1] - d, rect[2] + d, rect[3] + d)


# ------------------------------------------------------------------ solids

class Entity:
    # One label: a conductor group, a dielectric material or the background.
    # parts: list of (rectangles, zlow, zhigh), rectangles in grid units

    def __init__(self, kind, name, permittivity=None):
        self.kind = kind  # "C" or "D"
        self.name = name
        self.permittivity = permittivity
        self.parts = []
        self.members = []  # conductor shortnames, for the C entities


def check_exclude_layers(scene, exclude_layers):
    # Raise ValueError when a name is not a METAL or VIA of the scene
    unknown = sorted(set(exclude_layers) - set(scene.layers))
    if unknown:
        raise ValueError(
            f"--exclude-layers: {', '.join(unknown)} not a METAL or VIA of this file; "
            f"valid layers: {', '.join(sorted(scene.layers))}")


def build_entities(scene, to_grid, field_margin, exclude_layers=()):
    check_exclude_layers(scene, exclude_layers)
    if len(scene.ground_planes) != 1:
        raise NotImplementedError(
            f"expected exactly one GROUND_PLANE (found {len(scene.ground_planes)})")
    ground_plane = scene.ground_planes[0]

    # conductor shapes, as rectangles per (group, layer)
    groups = {ground_plane.name: Entity("C", ground_plane.name)}
    shapes_by_layer = {}
    conductor_rects = []  # (group, layer, rectangles)
    for conductor in scene.conductors.values():
        group = conductor.shortname if conductor.net == FLOATING_NET else conductor.net
        entity = groups.setdefault(group, Entity("C", group))
        entity.members.append(conductor.shortname)
        for shape in conductor.shapes:
            if shape.layer_name in exclude_layers:
                continue  # as if the shape were not in the file
            rects = shape_rectangles(shape, conductor, to_grid)
            shapes_by_layer.setdefault(shape.layer_name, []).extend(rects)
            conductor_rects.append((group, shape.layer_name, rects))

    # dielectrics, ascending wrap depth, ties in file order
    chains = {}
    ordered = []
    for index, dielectric in enumerate(scene.dielectrics):
        if dielectric.kind == "BACKGROUND":
            continue
        chain = scene.wrap_chain(dielectric.name)
        chains[dielectric.name] = chain
        ordered.append((chain.depth, index, dielectric))
    ordered.sort(key=lambda entry: (entry[0], entry[1]))

    # field
    field = None
    if scene.domain.box is not None:
        llx, lly, _, urx, ury, _ = scene.domain.box
        field = (to_grid(llx), to_grid(lly), to_grid(urx), to_grid(ury))
    else:
        reach = {}
        for _, _, dielectric in ordered:
            if dielectric.kind == "CONFORMAL" and dielectric.thickness_on_field == 0:
                chain = chains[dielectric.name]
                if chain.root in scene.layers:
                    reach[chain.root] = max(reach.get(chain.root, 0), to_grid(chain.lateral))
        bounds = None
        for _, layer, rects in conductor_rects:
            for rect in rects:
                r = _grow(rect, reach.get(layer, 0))
                bounds = r if bounds is None else (min(bounds[0], r[0]), min(bounds[1], r[1]),
                                                   max(bounds[2], r[2]), max(bounds[3], r[3]))
        if bounds is None:
            raise NotImplementedError(
                "the scene has neither a DOMAIN_BOX nor conductor shapes to bound the field with")
        if scene.domain.margin is not None:
            mx, my = to_grid(scene.domain.margin[0]), to_grid(scene.domain.margin[1])
        else:
            mx = my = to_grid(field_margin)
        field = (bounds[0] - mx, bounds[1] - my, bounds[2] + mx, bounds[3] + my)

    # conductor parts
    groups[ground_plane.name].parts.append(
        ([field], to_grid(ground_plane.zlow), to_grid(ground_plane.zhigh)))
    for group, layer_name, rects in conductor_rects:
        layer = scene.layers[layer_name]
        if rects:
            groups[group].parts.append((rects, to_grid(layer.zlow), to_grid(layer.zhigh)))

    # dielectric parts
    dielectrics = []
    for _, _, dielectric in ordered:
        entity = Entity("D", dielectric.name, dielectric.permittivity)
        if dielectric.kind == "SIMPLE":
            entity.parts.append(([field], to_grid(dielectric.zlow), to_grid(dielectric.zhigh)))
        else:
            chain = chains[dielectric.name]
            if chain.root == ground_plane.name:
                footprint = [field]
                zlow, zhigh = to_grid(ground_plane.zlow), to_grid(ground_plane.zhigh)
            else:
                root = scene.layers[chain.root]
                footprint = shapes_by_layer.get(chain.root, [])
                zlow, zhigh = to_grid(root.zlow), to_grid(root.zhigh)
            lateral = to_grid(chain.lateral)
            if lateral:
                grown = [c for c in (_clip(_grow(r, lateral), field) for r in footprint) if c]
            else:
                grown = list(footprint)
            if grown:
                entity.parts.append((grown, zlow, zhigh + to_grid(chain.over)))
            on_field = to_grid(dielectric.thickness_on_field)
            if on_field > 0:
                # field minus grown, resolved on the cell grid (see below)
                entity.parts.append((("FIELD_MINUS", field, grown), zlow, zlow + on_field))
        dielectrics.append(entity)

    conductors = list(groups.values())
    return conductors, dielectrics, field


# -------------------------------------------------------------- cell grid

def merge_cells(cells):
    # cells: dict v -> list of u (unit cells (u, v)). 
    # Returns rectangles (u0, v0, u1, v1) in cell indices, half open
    rects = []
    open_runs = {}  # (u0, u1) -> v start
    last_v = None
    for v in sorted(cells):
        us = sorted(cells[v])
        runs = set()
        start = prev = us[0]
        for u in us[1:]:
            if u != prev + 1:
                runs.add((start, prev + 1))
                start = u
            prev = u
        runs.add((start, prev + 1))
        contiguous = last_v is not None and v == last_v + 1
        for run in list(open_runs):
            if not contiguous or run not in runs:
                rects.append((run[0], open_runs.pop(run), run[1], last_v + 1))
        for run in runs:
            open_runs.setdefault(run, v)
        last_v = v
    for run, v0 in open_runs.items():
        rects.append((run[0], v0, run[1], last_v + 1))
    return rects


class RectilinearModel:
    def __init__(self, scene, field_margin=8.0, exclude_layers=()):
        self.scene = scene
        self.to_grid = _Grid(scene.grid)
        self.conductors, self.dielectrics, self.field = build_entities(
            scene, self.to_grid, field_margin, tuple(exclude_layers))
        self.background = scene.background.permittivity

        # labels: 0 background, then conductors, then dielectrics, in
        # precedence order (a smaller label wins)
        self.entities = [None] + self.conductors + self.dielectrics
        self.is_conductor = [False] + [True] * len(self.conductors) + [False] * len(self.dielectrics)
        self.permittivity = [self.background] + [None] * len(self.conductors) + \
            [d.permittivity for d in self.dielectrics]

        xs, ys, zs = set(), set(), set()
        for entity in self.entities[1:]:
            for rects, zlow, zhigh in entity.parts:
                if zhigh <= zlow:
                    continue
                zs.update((zlow, zhigh))
                if isinstance(rects, tuple):  # FIELD_MINUS
                    rects = [rects[1]] + rects[2]
                for r in rects:
                    xs.update((r[0], r[2]))
                    ys.update((r[1], r[3]))
        self.xs, self.ys, self.zs = sorted(xs), sorted(ys), sorted(zs)
        self.ix = {x: i for i, x in enumerate(self.xs)}
        self.iy = {y: j for j, y in enumerate(self.ys)}
        self.nx, self.ny = len(self.xs) - 1, len(self.ys) - 1

        # parts in cell indices
        self.parts = []  # (label, [(i0, j0, i1, j1)], zlow, zhigh)
        for label in range(len(self.entities) - 1, 0, -1):  # lowest precedence first
            for rects, zlow, zhigh in self.entities[label].parts:
                if zhigh <= zlow:
                    continue
                if isinstance(rects, tuple):
                    index_rects = self._field_minus(rects[1], rects[2])
                else:
                    index_rects = [self._index(r) for r in rects]
                self.parts.append((label, index_rects, zlow, zhigh))

    def _index(self, r):
        return (self.ix[r[0]], self.iy[r[1]], self.ix[r[2]], self.iy[r[3]])

    def _field_minus(self, field, holes):
        i0, j0, i1, j1 = self._index(field)
        mask = {j: [True] * (i1 - i0) for j in range(j0, j1)}
        for hole in holes:
            h = self._index(hole)
            for j in range(max(h[1], j0), min(h[3], j1)):
                row = mask[j]
                for i in range(max(h[0], i0), min(h[2], i1)):
                    row[i - i0] = False
        cells = {}
        for j, row in mask.items():
            us = [i0 + k for k, inside in enumerate(row) if inside]
            if us:
                cells[j] = us
        return [(u0, v0, u1, v1) for u0, v0, u1, v1 in merge_cells(cells)] if cells else []

    def slab_labels(self, zlow, zhigh, dielectrics_only=False):
        grid = [[BACKGROUND] * self.nx for _ in range(self.ny)]
        for label, rects, pz0, pz1 in self.parts:
            if dielectrics_only and self.is_conductor[label]:
                continue
            if pz0 <= zlow and zhigh <= pz1:
                for i0, j0, i1, j1 in rects:
                    run = [label] * (i1 - i0)
                    for j in range(j0, j1):
                        grid[j][i0:i1] = run
        return grid

    # -------------------------------------------------------------- faces

    def _faces(self, lo, hi, horizontal, under=None):
        #Panels between a cell with label lo (lower coordinate side) and
        # one with label hi. Yields ('D', axis-independent key) or ('C', key).
        # under(side) gives the permittivity of the dielectric a conductor
        # displaces in the lo or hi cell; it is only called when two different
        # conductors touch
        if lo == hi:
            return ()
        c_lo, c_hi = self.is_conductor[lo], self.is_conductor[hi]
        if not c_lo and not c_hi:
            e_lo, e_hi = self.permittivity[lo], self.permittivity[hi]
            if abs(e_lo - e_hi) <= EPS_TOL:
                return ()
            return (("D", (e_hi, e_lo)),)
        if c_lo and c_hi:
            self.contacts.add(tuple(sorted((self.entities[lo].name, self.entities[hi].name))))
            # Each face sees the dielectric the other conductor displaces,
            # as if that conductor were not there. Horizontally only the upper
            # conductor's bottom face is written (the lower one is open there).
            if horizontal:
                return (("C", (hi, under("lo"))),)
            return (("C", (lo, under("hi"))), ("C", (hi, under("lo"))))
        if c_hi:
            return (("C", (hi, self.permittivity[lo])),)
        return (("C", (lo, self.permittivity[hi])),)

    def collect_faces(self):
        """dict (kind, key, axis, plane index) -> dict v -> [u]"""
        faces = {}
        self.contacts = set()
        memo = {}

        dielectric_grids = {}

        def dielectric_permittivity(cell):
            s, i, j = cell
            if s < 0 or s >= len(slabs) or not (0 <= i < self.nx and 0 <= j < self.ny):
                return self.background
            if s not in dielectric_grids:
                dielectric_grids[s] = self.slab_labels(*slabs[s], dielectrics_only=True)
            return self.permittivity[dielectric_grids[s][j][i]]

        def add(lo, hi, horizontal, axis, plane, u, v):
            if self.is_conductor[lo] and self.is_conductor[hi]:
                # touching conductors: depends on the cells, not just the labels
                if axis == "z":
                    cells = {"lo": (plane - 1, u, v), "hi": (plane, u, v)}
                elif axis == "x":
                    cells = {"lo": (v, plane - 1, u), "hi": (v, plane, u)}
                else:
                    cells = {"lo": (v, u, plane - 1), "hi": (v, u, plane)}
                found = self._faces(lo, hi, horizontal,
                                    lambda side: dielectric_permittivity(cells[side]))
            else:
                pair = (lo, hi, horizontal)
                found = memo.get(pair)
                if found is None:
                    found = memo[pair] = self._faces(lo, hi, horizontal)
            for kind, key in found:
                faces.setdefault((kind, key, axis, plane), {}).setdefault(v, []).append(u)

        empty = [[BACKGROUND] * self.nx for _ in range(self.ny)]
        previous = empty
        slabs = list(zip(self.zs, self.zs[1:]))
        for s in range(len(slabs) + 1):
            last = s == len(slabs)
            current = empty if last else self.slab_labels(*slabs[s])
            # horizontal faces at zs[s], between previous (below) and current (above)
            for j in range(self.ny):
                below, above = previous[j], current[j]
                if below == above:
                    continue
                for i in range(self.nx):
                    if below[i] != above[i]:
                        add(below[i], above[i], True, "z", s, i, j)
            if last:
                break
            # faces normal to x, at x plane i, cell (u=j, v=s)
            for j, row in enumerate(current):
                if row.count(row[0]) == self.nx:  # uniform: only the two ends
                    if row[0] != BACKGROUND:
                        add(BACKGROUND, row[0], False, "x", 0, j, s)
                        add(row[0], BACKGROUND, False, "x", self.nx, j, s)
                    continue
                padded = [BACKGROUND] + row + [BACKGROUND]
                for i in range(self.nx + 1):
                    if padded[i] != padded[i + 1]:
                        add(padded[i], padded[i + 1], False, "x", i, j, s)
            # faces normal to y, at y plane j, cell (u=i, v=s)
            empty_row = empty[0]
            for j in range(self.ny + 1):
                lo = current[j - 1] if j > 0 else empty_row
                hi = current[j] if j < self.ny else empty_row
                if lo == hi:
                    continue
                for i in range(self.nx):
                    if lo[i] != hi[i]:
                        add(lo[i], hi[i], False, "y", j, i, s)
            previous = current
        return faces

    # -------------------------------------------------------------- quads

    def quad(self, axis, plane, u0, v0, u1, v1):
        """Four corners (FasterCap X, Y, Z) of a merged face, in grid units."""
        xs, ys, zs = self.xs, self.ys, self.zs
        if axis == "z":
            z = zs[plane]
            x0, x1, y0, y1 = xs[u0], xs[u1], ys[v0], ys[v1]
            pts = [(x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z)]
        elif axis == "x":
            x = xs[plane]
            y0, y1, z0, z1 = ys[u0], ys[u1], zs[v0], zs[v1]
            pts = [(x, y0, z0), (x, y1, z0), (x, y1, z1), (x, y0, z1)]
        else:
            y = ys[plane]
            x0, x1, z0, z1 = xs[u0], xs[u1], zs[v0], zs[v1]
            pts = [(x0, y, z0), (x1, y, z0), (x1, y, z1), (x0, y, z1)]
        return [(x, z, y) for x, y, z in pts]  # FasterCap: X=x, Y=z, Z=y

    # -------------------------------------------------------------- boxes

    def boxes(self):
        # The model as non-overlapping 3D boxes, one material each:
        # (label, x0, y0, x1, y1, z0, z1) in grid units, background left out.
        # Cells are merged into rectangles per slab, and a rectangle that
        # continues with the same label in the next slab is extended
        result = []
        open_boxes = {}  # (label, i0, j0, i1, j1) -> slab index where it started
        cell_volume = {}
        slabs = list(zip(self.zs, self.zs[1:]))
        for s in range(len(slabs) + 1):
            current = set()
            if s < len(slabs):
                grid = self.slab_labels(*slabs[s])
                by_label = {}
                dz = slabs[s][1] - slabs[s][0]
                for j, row in enumerate(grid):
                    dy = self.ys[j + 1] - self.ys[j]
                    for i, label in enumerate(row):
                        if label != BACKGROUND:
                            by_label.setdefault(label, {}).setdefault(j, []).append(i)
                            cell_volume[label] = cell_volume.get(label, 0) + \
                                (self.xs[i + 1] - self.xs[i]) * dy * dz
                for label, cells in by_label.items():
                    for i0, j0, i1, j1 in merge_cells(cells):
                        current.add((label, i0, j0, i1, j1))
            for key in list(open_boxes):
                if key not in current:
                    label, i0, j0, i1, j1 = key
                    result.append((label, self.xs[i0], self.ys[j0], self.xs[i1], self.ys[j1],
                                   self.zs[open_boxes.pop(key)], self.zs[s]))
            for key in current:
                open_boxes.setdefault(key, s)

        # the boxes are disjoint by construction, so equal volumes per label
        # mean they cover exactly the cells of that label
        box_volume = {}
        for label, x0, y0, x1, y1, z0, z1 in result:
            box_volume[label] = box_volume.get(label, 0) + (x1 - x0) * (y1 - y0) * (z1 - z0)
        if box_volume != cell_volume:
            raise RuntimeError("internal error: the boxes do not cover the cells of the model")
        return result


def sanitize_name(name, letter_first=False):
    name = re.sub(r"[^A-Za-z0-9_.\-]", "_", name) or "_"
    if letter_first and not name[0].isalpha():
        name = "n" + name
    return name


def conductor_names(model, letter_first=False):
    # Solver names of the conductors, {label: name}: the net (or FLOATING
    # shortname) sanitized, made unique with a numeric suffix
    names, used = {}, set()
    for label in range(1, len(model.conductors) + 1):
        base = sanitize_name(model.entities[label].name, letter_first)
        name, k = base, 1
        while name in used:
            k += 1
            name = f"{base}_{k}"
        used.add(name)
        names[label] = name
    return names
