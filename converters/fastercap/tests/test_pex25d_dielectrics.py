import subprocess
import sys
from pathlib import Path

import pytest

# test_pex25d_dielectrics.py
#
# Coverage of the DIELECTRIC_SIMPLE handling in C25D2FasterCap.py:
#   1. Layers: bands cut at their boundaries inside the domain, neighbours with
#      the same permittivity merged (checked against the Universal Format file
#      of the same OpenRCX pattern).
#   2. Horizontal interfaces: permittivity above as outperm, below as inperm,
#      reference point above the plane; holes where a conductor reaches the
#      plane's height.
#   3. Side faces: non-background layers closed against the background, with
#      the reference point inside the layer ('-').
#   4. Conductor faces: side faces split at layer boundaries, each with the
#      permittivity next to it.
#   5. Nets: a conductor on the ground plane's net is part of the ground.
#   6. _subtract_rectangles on its own.

THIS_DIR = Path(__file__).parent
CONVERTER_SRC_DIR = THIS_DIR.parent / "src"
COMMON_SRC_DIR = THIS_DIR.parent.parent / "common" / "src"
sys.path.insert(0, str(CONVERTER_SRC_DIR))
sys.path.insert(0, str(COMMON_SRC_DIR))

from C25D2FasterCap import _subtract_rectangles, dielectric_layers, resolve_domain_box  # noqa: E402
from C25D_parser import parse_c25d  # noqa: E402

FIXTURES = THIS_DIR.parent.parent / "common" / "tests" / "fixtures" / "pex25d"
TWO_LAYERS_PATH = FIXTURES / "parallel_plate_two_layers.pex25d"
OVER_PATH = FIXTURES / "openrcx_over_m1om0.pex25d"
UNDER_PATH = FIXTURES / "openrcx_under_m1um2.pex25d"
UF_TEST1_PATH = THIS_DIR / "fixtures" / "universal_input" / "Test1" / "wires"


def run_converter(path: Path, output_dir: Path) -> Path:
    result = subprocess.run(
        [sys.executable, str(CONVERTER_SRC_DIR / "C25D2FasterCap.py"), str(path), str(output_dir)],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    return output_dir / (path.stem + ".lst")


def d_records(lst_path: Path):
    """{file name: (outperm, inperm, ref y, ref on inperm side)} of the D records."""
    records = {}
    for line in lst_path.read_text().splitlines():
        tokens = line.split()
        if tokens and tokens[0] == "D":
            records[Path(tokens[1]).name] = (float(tokens[2]), float(tokens[3]),
                                             float(tokens[8]), tokens[-1] == "-")
    return records


def c_lines(lst_path: Path):
    return [l for l in lst_path.read_text().splitlines() if l.startswith("C ")]


def quads(panel_path: Path):
    """[(x0, y, z0, x1, z1)] of the Q panels of a horizontal panel file."""
    result = []
    for line in panel_path.read_text().splitlines():
        tokens = line.split()
        if tokens and tokens[0] == "Q":
            v = [float(t) for t in tokens[2:14]]
            xs, ys, zs = v[0::3], v[1::3], v[2::3]
            assert len(set(ys)) == 1, "a horizontal panel must lie in one plane"
            result.append((min(xs), ys[0], min(zs), max(xs), max(zs)))
    return result


def area(panels):
    return sum((x1 - x0) * (z1 - z0) for x0, _, z0, x1, z1 in panels)


def uf_band_permittivities(path: Path):
    """Permittivity of every UF DIELECTRIC band above z=0, bottom-up."""
    result = []
    for line in path.read_text().splitlines():
        tokens = line.split()
        if tokens and tokens[0] == "DIELECTRIC":
            h = tokens.index("HEIGHT")
            if float(tokens[h + 2]) > 0.0:
                result.append(float(tokens[tokens.index("EPSILON") + 1]))
    return result


# --------------------------------------------------------- two layers

class TestTwoLayerPlate:
    @pytest.fixture(scope="class")
    def lst(self, tmp_path_factory):
        return run_converter(TWO_LAYERS_PATH, tmp_path_factory.mktemp("out"))

    def test_one_interface_at_the_layer_boundary(self, lst):
        dielectrics = lst.parent / "Dielectrics"
        assert (dielectrics / "interface_0.txt").exists()
        assert not (dielectrics / "interface_1.txt").exists()
        panels = quads(dielectrics / "interface_0.txt")
        assert all(p[1] == pytest.approx(1.0) for p in panels)
        # nothing reaches z=1.0, so the interface covers the whole domain (90 x 90)
        assert area(panels) == pytest.approx(90.0 * 90.0)

    def test_interface_permittivities_and_reference_point(self, lst):
        outperm, inperm, ref_y, ref_inside = d_records(lst)["interface_0.txt"]
        assert outperm == pytest.approx(2e-6)   # above: the background
        assert inperm == pytest.approx(4e-6)    # below: the lower layer
        assert ref_y > 1.0
        assert not ref_inside

    def test_lower_layer_closed_against_the_background(self, lst):
        outperm, inperm, ref_y, ref_inside = d_records(lst)["layer_0-sides.txt"]
        assert (outperm, inperm) == (pytest.approx(2e-6), pytest.approx(4e-6))
        assert 0.0 < ref_y < 1.0
        assert ref_inside
        # the upper layer is the background, so it needs no side faces
        assert set(d_records(lst)) == {"interface_0.txt", "layer_0-sides.txt"}

    def test_conductor_faces_see_the_right_layer(self, lst):
        lines = c_lines(lst)
        ground_top = next(l for l in lines if "wire_SUB-top" in l)
        assert " 4e-06 " in ground_top
        # bottom and sides face the background (epsr 2.0), not vacuum
        ground_outer = [l for l in lines if "wire_SUB-bottom" in l or "wire_SUB-sides" in l]
        assert len(ground_outer) == 2
        assert all(" 2e-06 " in l for l in ground_outer)
        plate = [l for l in lines if "wire_PLATE_M1" in l]
        assert len(plate) == 3
        assert all(" 2e-06 " in l for l in plate)


# ----------------------------------------------------- OpenRCX Test1

class TestOpenRcxOverPattern:
    @pytest.fixture(scope="class")
    def lst(self, tmp_path_factory):
        return run_converter(OVER_PATH, tmp_path_factory.mktemp("out"))

    @pytest.fixture(scope="class")
    def layers(self):
        scene = parse_c25d(str(OVER_PATH))
        return dielectric_layers(scene, resolve_domain_box(scene))

    def test_layers_match_universal_format(self, layers):
        # the UF bands, with equal neighbours merged
        expected = []
        for epsilon in uf_band_permittivities(UF_TEST1_PATH):
            if not expected or expected[-1] != pytest.approx(epsilon):
                expected.append(epsilon)
        assert [l[2] for l in layers] == pytest.approx(expected)
        assert layers[0][0] == pytest.approx(0.0)      # ground plane top
        assert layers[-1][1] == pytest.approx(13.93)   # domain top

    def test_one_interface_per_permittivity_change(self, lst, layers):
        # the top layer is the background and there is a ground plane, so the
        # stack needs no top or bottom closure
        interfaces = [n for n in d_records(lst) if n.startswith("interface_")]
        assert len(interfaces) == len(layers) - 1

    def test_side_faces_for_every_non_background_layer(self, lst, layers):
        sides = [n for n in d_records(lst) if n.endswith("-sides.txt")]
        assert len(sides) == sum(1 for l in layers if l[2] != pytest.approx(2.9))

    def test_interface_has_holes_at_the_wires(self, lst):
        # the 4.3 | 4.9 interface at z=0.70 runs through the three M1 wires
        dielectrics = lst.parent / "Dielectrics"
        name, panels = next((f.name, quads(f)) for f in sorted(dielectrics.glob("interface_*.txt"))
                            if quads(f)[0][1] == pytest.approx(0.70))
        domain = 2.1 * 2.8
        wires = 3 * 0.14 * 1.4
        assert area(panels) == pytest.approx(domain - wires)
        outperm, inperm, ref_y, ref_inside = d_records(lst)[name]
        assert (outperm, inperm) == (pytest.approx(4.9e-6), pytest.approx(4.3e-6))
        assert ref_y > 0.70 and not ref_inside

    def test_wire_side_faces_split_per_layer(self, lst):
        # M1 (0.65 .. 0.90) crosses 4.3 | 4.9 | 4.1
        lines = c_lines(lst)
        for k, epsilon in enumerate(["4.3e-06", "4.9e-06", "4.1e-06"]):
            line = next(l for l in lines if f"wire_M1_w2_M1-sides_{k}.txt" in l)
            assert f" {epsilon} " in line
        assert not any("wire_M1_w2_M1-sides_3.txt" in l for l in lines)


# ------------------------------------------------------- OpenRCX Under

class TestUpperPlaneJoinsTheGround:
    @pytest.fixture(scope="class")
    def lst(self, tmp_path_factory):
        return run_converter(UNDER_PATH, tmp_path_factory.mktemp("out"))

    def test_upper_plane_is_in_the_ground_conductor(self, lst):
        lines = lst.read_text().splitlines()
        start = lines.index("* gnd (ground plane)")
        chain = []
        for line in lines[start + 2:]:
            if not line.startswith("C "):
                break
            chain.append(line)
        assert any("wire_gnd-top" in l for l in chain)
        assert any("wire_gnd_M2_M2-bottom" in l for l in chain)
        # every record but the last continues the same conductor
        assert all(l.rstrip().endswith("+") for l in chain[:-1])
        assert not chain[-1].rstrip().endswith("+")

    def test_no_separate_conductor_for_the_ground_net(self, lst):
        assert "* gnd" not in lst.read_text().splitlines()


# --------------------------------------------------- rectangle cutting

class TestSubtractRectangles:
    def test_no_holes(self):
        assert _subtract_rectangles((0, 0, 4, 2), []) == [(0, 0, 4, 2)]

    def test_hole_in_the_middle(self):
        pieces = _subtract_rectangles((0, 0, 4, 4), [(1, 1, 3, 3)])
        assert sum((x1 - x0) * (y1 - y0) for x0, y0, x1, y1 in pieces) == pytest.approx(12.0)
        for x0, y0, x1, y1 in pieces:
            assert x1 <= 1 or x0 >= 3 or y1 <= 1 or y0 >= 3  # no overlap with the hole

    def test_hole_outside_is_ignored(self):
        assert _subtract_rectangles((0, 0, 1, 1), [(2, 2, 3, 3)]) == [(0, 0, 1, 1)]

    def test_hole_covering_everything(self):
        assert _subtract_rectangles((0, 0, 1, 1), [(-1, -1, 2, 2)]) == []
