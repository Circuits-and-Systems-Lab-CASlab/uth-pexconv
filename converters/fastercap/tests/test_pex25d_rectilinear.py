import math
import subprocess
import sys
from pathlib import Path

import pytest

# test_pex25d_rectilinear.py
#
# Coverage of the rectilinear PEX25D model (pex25d_rectilinear.py) and of the
# PEX25D records it needs from C25D_parser.py:
#   1. Parser: '\' continuation, comments, POLYGON with HOLE, CONFORMAL z
#      extent and WRAPS chain, RESISTANCE/TERMINAL kept.
#   2. polygon_rectangles on its own.
#   3. Panel areas of a small scene worked out by hand: an L-shaped wire in a
#      conformal film inside a band, over a ground plane.
#   4. Nets: touching shapes of one net have no faces between them; FLOATING
#      conductors stay separate.
#   5. Engine choice and the non-Manhattan error.

THIS_DIR = Path(__file__).parent
CONVERTER_SRC_DIR = THIS_DIR.parent / "src"
COMMON_SRC_DIR = THIS_DIR.parent.parent / "common" / "src"
sys.path.insert(0, str(CONVERTER_SRC_DIR))
sys.path.insert(0, str(COMMON_SRC_DIR))

from C25D2FasterCap import choose_engine  # noqa: E402
from C25D_parser import parse_c25d  # noqa: E402
from pex25d_rectilinear import polygon_rectangles  # noqa: E402

HEADER = """PEX25D 1.0
UNITS LENGTH um GRID 0.001
"""

# L-shaped wire (area 3, perimeter 8, 1 um thick) in a conformal film
# (0.25 beside, 0.5 over, nothing on the field) that wins over the band.
L_SCENE = HEADER + """
GROUND_PLANE sub Z_OFFSETS -1.0 0.0
METAL m1 Z_OFFSETS 1.0 2.0
METAL m2 Z_OFFSETS 3.0 4.0
# a comment ending in a backslash does not continue \\
DIELECTRIC_CONFORMAL nit WRAPS m1 PERMITTIVITY 7.0 \\
    THICKNESS_OVER_WRAPPED 0.5 THICKNESS_BESIDE_WRAPPED 0.25 THICKNESS_ON_FIELD 0.0
DIELECTRIC_SIMPLE ox WRAPS nit PERMITTIVITY 4.0 BETWEEN sub m2
DIELECTRIC_BACKGROUND air PERMITTIVITY 1.0
RESISTANCE METAL m1 SHEET 0.1
CONDUCTOR a netA
POLYGON CONDUCTOR a LAYER m1 \\
    OUTER 0 0 2 0 2 1 1 1 1 2 0 2
TERMINAL pin:a CONDUCTOR a LAYER m1 KIND PIN LL 0.1 0.1 UR 0.2 0.2
DOMAIN_BOX LL -2 -2 -1 UR 4 4 5
"""


def write(tmp_path, text, name="scene.pex25d"):
    path = tmp_path / name
    path.write_text(text)
    return path


def run_converter(path, output_dir, *options):
    result = subprocess.run(
        [sys.executable, str(CONVERTER_SRC_DIR / "C25D2FasterCap.py"), *options,
         str(path), str(output_dir)],
        capture_output=True, text=True,
    )
    return result


def _area(points):
    sx = sy = sz = 0.0
    p0 = points[0]
    for p1, p2 in zip(points[1:], points[2:]):
        a = [p1[k] - p0[k] for k in range(3)]
        b = [p2[k] - p0[k] for k in range(3)]
        sx += a[1] * b[2] - a[2] * b[1]
        sy += a[2] * b[0] - a[0] * b[2]
        sz += a[0] * b[1] - a[1] * b[0]
    return 0.5 * math.sqrt(sx * sx + sy * sy + sz * sz)


def panel_areas(lst_path):
    """({(conductor, eps): area}, {(eps, eps) sorted: area}) with eps unscaled."""
    conductors, dielectrics = {}, {}
    for line in lst_path.read_text().splitlines():
        t = line.split()
        if not t or t[0] not in ("C", "D"):
            continue
        area, name = 0.0, None
        for q in Path(t[1]).read_text().splitlines():
            v = q.split()
            if v and v[0] == "Q":
                name = v[1]
                c = [float(x) for x in v[2:14]]
                area += _area([c[0:3], c[3:6], c[6:9], c[9:12]])
        if t[0] == "C":
            key = (name, round(float(t[2]) / 1e-6, 6))
            conductors[key] = conductors.get(key, 0.0) + area
        else:
            a, b = round(float(t[2]) / 1e-6, 6), round(float(t[3]) / 1e-6, 6)
            key = (min(a, b), max(a, b))
            dielectrics[key] = dielectrics.get(key, 0.0) + area
    return conductors, dielectrics


# ------------------------------------------------------------------ parser

class TestParser:
    def test_polygon_continuation_and_conformal(self, tmp_path):
        scene = parse_c25d(str(write(tmp_path, L_SCENE)))
        shape = scene.conductors["a"].shapes[0]
        assert shape.kind == "POLYGON"
        assert shape.outer == [(0, 0), (2, 0), (2, 1), (1, 1), (1, 2), (0, 2)]
        assert (shape.llx, shape.lly, shape.urx, shape.ury) == (0, 0, 2, 2)
        assert shape.non_manhattan_edge() is None

        nit = scene.dielectric("nit")
        assert nit.kind == "CONFORMAL"
        # bottom of m1 to max(top + over, bottom + on_field)
        assert (nit.zlow, nit.zhigh) == (1.0, 2.5)
        chain = scene.wrap_chain("ox")
        assert (chain.depth, chain.root, chain.lateral, chain.over) == (2, "m1", 0.25, 0.5)

    def test_resistance_and_terminal_are_kept(self, tmp_path):
        scene = parse_c25d(str(write(tmp_path, L_SCENE)))
        assert scene.resistances[0][:3] == ["RESISTANCE", "METAL", "m1"]
        assert scene.terminals[0][1] == "pin:a"

    def test_polygon_with_hole(self, tmp_path):
        text = L_SCENE.replace(
            "POLYGON CONDUCTOR a LAYER m1 \\\n    OUTER 0 0 2 0 2 1 1 1 1 2 0 2",
            "POLYGON CONDUCTOR a LAYER m1 OUTER 0 0 3 0 3 3 0 3 HOLE 1 1 2 1 2 2 1 2")
        shape = parse_c25d(str(write(tmp_path, text))).conductors["a"].shapes[0]
        assert shape.holes == [[(1, 1), (2, 1), (2, 2), (1, 2)]]

    def test_on_field_can_reach_higher_than_over(self, tmp_path):
        text = L_SCENE.replace("THICKNESS_ON_FIELD 0.0", "THICKNESS_ON_FIELD 2.0")
        nit = parse_c25d(str(write(tmp_path, text))).dielectric("nit")
        assert (nit.zlow, nit.zhigh) == (1.0, 3.0)


# ---------------------------------------------------------------- polygons

def _total(rects):
    return sum((x1 - x0) * (y1 - y0) for x0, y0, x1, y1 in rects)


class TestPolygonRectangles:
    def test_l_shape(self):
        rects = polygon_rectangles([[(0, 0), (20, 0), (20, 10), (10, 10), (10, 20), (0, 20)]])
        assert _total(rects) == 300

    def test_hole(self):
        rects = polygon_rectangles([[(0, 0), (30, 0), (30, 30), (0, 30)],
                                    [(10, 10), (20, 10), (20, 20), (10, 20)]])
        assert _total(rects) == 800
        for x0, y0, x1, y1 in rects:  # nothing inside the hole
            assert not (x0 < 15 < x1 and y0 < 15 < y1)

    def test_clockwise_ring(self):
        rects = polygon_rectangles([[(0, 0), (0, 10), (10, 10), (10, 0)]])
        assert rects == [(0, 0, 10, 10)]


# ------------------------------------------------------------ panel areas

class TestLShapeInFilm:
    @pytest.fixture
    def areas(self, tmp_path):
        result = run_converter(write(tmp_path, L_SCENE), tmp_path / "out")
        assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        assert "rectilinear model" in result.stdout
        return panel_areas(tmp_path / "out" / "scene.lst")

    def test_wire_bottom_sees_the_band(self, areas):
        conductors, _ = areas
        assert conductors[("netA", 4.0)] == pytest.approx(3.0)

    def test_wire_top_and_sides_see_the_film(self, areas):
        conductors, _ = areas
        assert conductors[("netA", 7.0)] == pytest.approx(3.0 + 8.0)

    def test_ground_plane(self, areas):
        conductors, _ = areas
        # field 6 x 6: bottom and sides against the background, top in the band
        assert conductors[("sub", 1.0)] == pytest.approx(36.0 + 24.0)
        assert conductors[("sub", 4.0)] == pytest.approx(36.0)

    def test_band_closed_against_the_background(self, areas):
        _, dielectrics = areas
        # band from the plane's top (the plane wins below) to z = 3
        assert dielectrics[(1.0, 4.0)] == pytest.approx(36.0 + 24.0 * 3.0)

    def test_film_against_the_band(self, areas):
        _, dielectrics = areas
        # grown L: 5.25 um^2, perimeter 10, from z = 1 to 2.5; its bottom
        # minus the wire
        assert dielectrics[(4.0, 7.0)] == pytest.approx(5.25 + (5.25 - 3.0) + 10.0 * 1.5)

    def test_no_other_panels(self, areas):
        conductors, dielectrics = areas
        assert set(conductors) == {("netA", 4.0), ("netA", 7.0), ("sub", 1.0), ("sub", 4.0)}
        assert set(dielectrics) == {(1.0, 4.0), (4.0, 7.0)}


class TestDielectricReferencePoints:
    def test_reference_point_lies_beyond_the_model_on_the_outperm_side(self, tmp_path):
        assert run_converter(write(tmp_path, L_SCENE), tmp_path / "out").returncode == 0
        for line in (tmp_path / "out" / "scene.lst").read_text().splitlines():
            t = line.split()
            if not t or t[0] != "D":
                continue
            axis = t[1].rsplit("_", 1)[1][0]  # d_<n>_<axis>.txt
            ref = {"x": float(t[7]), "z": float(t[8]), "y": float(t[9])}  # FasterCap X, Y=z, Z=y
            assert t[-1] != "-"
            limit = {"x": 4.0, "y": 4.0, "z": 3.0}[axis]
            assert ref[axis] > limit


# -------------------------------------------------------------------- nets

NETS_SCENE = HEADER + """
GROUND_PLANE sub Z_OFFSETS -1.0 0.0
METAL m1 Z_OFFSETS 1.0 2.0
DIELECTRIC_BACKGROUND air PERMITTIVITY 1.0
CONDUCTOR a1 netA
CONDUCTOR a2 netA
CONDUCTOR f1 FLOATING
CONDUCTOR f2 FLOATING
BOX CONDUCTOR a1 LAYER m1 LL 0 0 UR 1 1
POLYGON CONDUCTOR a2 LAYER m1 OUTER 1 0 2 0 2 1 1 1
BOX CONDUCTOR f1 LAYER m1 LL 5 0 UR 6 1
BOX CONDUCTOR f2 LAYER m1 LL 8 0 UR 9 1
DOMAIN_BOX LL -2 -2 -1 UR 11 3 5
"""


class TestNets:
    @pytest.fixture
    def areas(self, tmp_path):
        result = run_converter(write(tmp_path, NETS_SCENE), tmp_path / "out")
        assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        return panel_areas(tmp_path / "out" / "scene.lst")[0]

    def test_touching_shapes_of_one_net_have_no_inner_face(self, areas):
        # one 2 x 1 x 1 box: 2 + 2 + perimeter 6 x 1
        assert areas[("netA", 1.0)] == pytest.approx(10.0)

    def test_floating_conductors_stay_separate(self, areas):
        assert areas[("f1", 1.0)] == pytest.approx(6.0)
        assert areas[("f2", 1.0)] == pytest.approx(6.0)


CONTACT_SCENE = HEADER + """
GROUND_PLANE sub Z_OFFSETS -1.0 0.0
METAL m1 Z_OFFSETS 1.0 2.0
VIA ct CONNECTS sd m1
DIELECTRIC_SIMPLE ox WRAPS sub PERMITTIVITY 4.0 BETWEEN sub m1
DIELECTRIC_BACKGROUND air PERMITTIVITY 1.0
CONDUCTOR c netC
BOX CONDUCTOR c LAYER ct LL 0 0 UR 1 1
DOMAIN_BOX LL -2 -2 -1 UR 3 3 5
""".replace("VIA ct CONNECTS sd m1", "METAL sd Z_OFFSETS -0.5 0.0\nVIA ct CONNECTS sd m1")


class TestContactOnGroundPlane:
    def test_contact_bottom_sees_the_band_above_the_plane(self, tmp_path):
        # a 1 x 1 contact from z = 0 to 1 standing on the ground plane: its
        # bottom face sees what the plane displaces there, the band ox
        result = run_converter(write(tmp_path, CONTACT_SCENE), tmp_path / "out",
                               "--engine", "rectilinear")
        assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        assert "touch" in result.stderr
        conductors = panel_areas(tmp_path / "out" / "scene.lst")[0]
        assert conductors[("netC", 4.0)] == pytest.approx(1.0 + 4.0)  # bottom + sides
        assert conductors[("netC", 1.0)] == pytest.approx(1.0)  # top, above the band
        # the plane's top has a hole under the contact
        assert conductors[("sub", 4.0)] == pytest.approx(25.0 - 1.0)


class TestExcludeLayers:
    def test_excluded_contact_removes_the_short(self, tmp_path):
        result = run_converter(write(tmp_path, CONTACT_SCENE), tmp_path / "out",
                               "--exclude-layers", "ct")
        assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        assert "touch" not in result.stderr
        assert "netC" in result.stderr  # left out: no geometry left
        conductors = panel_areas(tmp_path / "out" / "scene.lst")[0]
        assert {name for name, _ in conductors} == {"sub"}
        assert conductors[("sub", 4.0)] == pytest.approx(25.0)  # no hole any more

    def test_unknown_layer(self, tmp_path):
        result = run_converter(write(tmp_path, CONTACT_SCENE), tmp_path / "out",
                               "--exclude-layers", "ct,nosuch")
        assert result.returncode != 0
        assert "nosuch" in result.stdout and "valid layers" in result.stdout

    def test_layers_engine_refuses(self, tmp_path):
        result = run_converter(write(tmp_path, CONTACT_SCENE), tmp_path / "out",
                               "--engine", "layers", "--exclude-layers", "ct")
        assert result.returncode != 0
        assert "rectilinear" in result.stdout


# ------------------------------------------------------------------ engine

class TestEngine:
    def test_auto_picks_rectilinear_for_polygons(self, tmp_path):
        assert choose_engine(parse_c25d(str(write(tmp_path, L_SCENE)))) == "rectilinear"

    def test_layers_engine_refuses_polygons(self, tmp_path):
        result = run_converter(write(tmp_path, L_SCENE), tmp_path / "out", "--engine", "layers")
        assert result.returncode != 0
        assert "--engine rectilinear" in result.stderr

    def test_non_manhattan_polygon_raises(self, tmp_path):
        text = L_SCENE.replace("OUTER 0 0 2 0 2 1 1 1 1 2 0 2", "OUTER 0 0 2 0 0 2")
        result = run_converter(write(tmp_path, text), tmp_path / "out")
        assert result.returncode != 0
        assert "non-Manhattan" in result.stderr

    def test_unknown_engine(self, tmp_path):
        result = run_converter(write(tmp_path, L_SCENE), tmp_path / "out", "--engine", "voxels")
        assert result.returncode != 0
        assert "Unknown engine" in result.stdout
