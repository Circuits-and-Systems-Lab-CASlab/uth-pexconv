import subprocess
import sys
from pathlib import Path

import pytest

# test_pex25d_parser.py
#
# Coverage of C25D_parser.py reading PEX25D 1.0 files:
#   1. Header and units - "PEX25D <version>" and "UNITS LENGTH <unit> GRID <value>".
#   2. DIELECTRIC_SIMPLE ... BETWEEN <below> <above> is resolved to the Z range
#      from the bottom of <below> to the bottom of <above>.
#   3. Cross-check against the Universal Format: the PEX25D file OpenRCX wrote
#      for pattern Test1 (TYP/Over3/M1oM0/W0.14_W0.14/S0.14_S0.14_L10) gives the
#      same permittivity as the UF file of that pattern at the middle of every
#      UF dielectric band.
#   4. An Under pattern, whose upper metal plane is a conductor on the ground
#      plane's net.
#   5. VIA ... CONNECTS <below> <above> is resolved to the gap between them.
#   6. C25D draft syntax and malformed PEX25D records fail with C25DParseError.
#   7. C25D2FasterCap.py converts the OpenRCX files end to end (the details of
#      its dielectric handling are tested in fastercap/tests).

THIS_DIR = Path(__file__).parent
COMMON_SRC_DIR = THIS_DIR.parent / "src"
FASTERCAP_SRC_DIR = THIS_DIR.parent.parent / "fastercap" / "src"
sys.path.insert(0, str(COMMON_SRC_DIR))

from C25D_parser import C25DParseError, parse_c25d  # noqa: E402

FIXTURES = THIS_DIR / "fixtures" / "pex25d"
OVER_PATH = FIXTURES / "openrcx_over_m1om0.pex25d"
UNDER_PATH = FIXTURES / "openrcx_under_m1um2.pex25d"
UF_TEST1_PATH = (THIS_DIR.parent.parent / "fastercap" / "tests" / "fixtures"
                 / "universal_input" / "Test1" / "wires")


def _write_snippet(tmp_path: Path, content: str, name: str = "snippet.pex25d") -> Path:
    path = tmp_path / name
    path.write_text(content)
    return path


def _dielectric(scene, name):
    return next(d for d in scene.dielectrics if d.name == name)


def _uf_bands(path: Path):
    """(name, zlow, zhigh, epsilon) of every DIELECTRIC record of a UF file."""
    bands = []
    for line in path.read_text().splitlines():
        tokens = line.split()
        if tokens and tokens[0] == "DIELECTRIC":
            h = tokens.index("HEIGHT")
            e = tokens.index("EPSILON")
            bands.append((tokens[1], float(tokens[h + 1]), float(tokens[h + 2]),
                          float(tokens[e + 1])))
    return bands


@pytest.fixture(scope="module")
def over():
    return parse_c25d(str(OVER_PATH))


@pytest.fixture(scope="module")
def under():
    return parse_c25d(str(UNDER_PATH))


class TestHeaderAndUnits:
    def test_format_and_version(self, over):
        assert over.format == "PEX25D"
        assert over.version == "1.0-rc1"

    def test_length_unit_and_grid(self, over):
        assert over.length_unit == "um"
        assert over.grid == pytest.approx(0.001)

    def test_quoted_meta_values(self, over):
        assert over.metadata["technology"] == "TYP"
        assert over.metadata["focus_conductor"] == "M1_w2"


class TestBetweenResolution:
    def test_stack_size(self, over):
        simple = [d for d in over.dielectrics if d.kind == "SIMPLE"]
        assert len(simple) == 41
        assert over.background.name == "air_2"
        assert over.background.permittivity == pytest.approx(2.9)

    def test_first_band_starts_at_ground_plane_bottom(self, over):
        band = _dielectric(over, "p1_1")
        assert band.between == ("gnd", "anchor_0")
        assert band.wraps == "gnd"
        assert band.zlow == pytest.approx(-0.1)   # bottom of the ground plane
        assert band.zhigh == pytest.approx(0.25)  # bottom of anchor_0

    def test_band_ending_at_a_wire_layer(self, over):
        band = _dielectric(over, "m1_2")
        assert band.between == ("anchor_1", "M1")
        assert (band.zlow, band.zhigh) == (pytest.approx(0.30), pytest.approx(0.65))

    def test_band_starting_at_a_wire_layer(self, over):
        band = _dielectric(over, "m1_3")
        assert band.between[0] == "M1"
        assert (band.zlow, band.zhigh) == (pytest.approx(0.65), pytest.approx(0.70))

    def test_band_between_two_anchors(self, over):
        band = _dielectric(over, "m1_4")
        assert (band.zlow, band.zhigh) == (pytest.approx(0.70), pytest.approx(0.75))
        assert band.permittivity == pytest.approx(4.9)


class TestMatchesUniversalFormat:
    def test_every_uf_band_has_the_same_permittivity(self, over):
        bands = _uf_bands(UF_TEST1_PATH)
        assert len(bands) == 42
        for name, zlow, zhigh, epsilon in bands:
            z_mid = (zlow + zhigh) / 2
            assert over.epsilon_at(0.0, 0.0, z_mid) == pytest.approx(epsilon), (
                f"UF band {name} ({zlow} .. {zhigh}, eps {epsilon}) differs at z={z_mid}"
            )

    def test_wires_match_universal_format(self, over):
        assert sorted(over.conductors) == ["M1_w1", "M1_w2", "M1_w3"]
        layer = over.layers["M1"]
        assert (layer.zlow, layer.zhigh) == (pytest.approx(0.65), pytest.approx(0.90))
        x_ranges = {name: (c.shapes[0].llx, c.shapes[0].urx)
                    for name, c in over.conductors.items()}
        assert x_ranges["M1_w1"] == (pytest.approx(-0.28), pytest.approx(-0.14))
        assert x_ranges["M1_w2"] == (pytest.approx(0.0), pytest.approx(0.14))
        assert x_ranges["M1_w3"] == (pytest.approx(0.28), pytest.approx(0.42))
        for conductor in over.conductors.values():
            assert conductor.shapes[0].ury == pytest.approx(1.4)  # wire LENGTH

    def test_domain_box(self, over):
        assert over.domain.box == pytest.approx((-0.98, 0.0, 0.0, 1.12, 2.8, 13.93))


class TestUpperPlane:
    def test_upper_plane_is_a_conductor_on_the_ground_net(self, under):
        plane = under.conductors["gnd_M2"]
        assert plane.net == under.ground_planes[0].name == "gnd"
        layer = under.layers["M2"]
        assert (layer.zlow, layer.zhigh) == (pytest.approx(1.17), pytest.approx(1.47))

    def test_upper_plane_spans_the_domain(self, under):
        shape = under.conductors["gnd_M2"].shapes[0]
        llx, lly, _, urx, ury, urz = under.domain.box
        assert (shape.llx, shape.lly, shape.urx, shape.ury) == pytest.approx((llx, lly, urx, ury))
        assert urz == pytest.approx(1.47)  # domain ends at the top of the plane

    def test_band_under_the_plane_is_the_background(self, under):
        assert under.background.name == "m2_3"
        assert under.epsilon_at(0.0, 0.0, 1.16) == pytest.approx(4.4)


class TestVia:
    def test_via_fills_the_gap_between_what_it_connects(self, tmp_path):
        path = _write_snippet(tmp_path, """
PEX25D 1.0-rc1
UNITS LENGTH um GRID 0.001
GROUND_PLANE gnd Z_OFFSETS -0.1 0.0
METAL M1 Z_OFFSETS 1.0 1.2
METAL M2 Z_OFFSETS 1.5 1.8
VIA V1 CONNECTS M1 M2
DIELECTRIC_BACKGROUND air PERMITTIVITY 1.0
""")
        via = parse_c25d(str(path)).layers["V1"]
        assert via.kind == "VIA"
        assert (via.zlow, via.zhigh) == (pytest.approx(1.2), pytest.approx(1.5))

    def test_via_endpoints_in_the_wrong_order(self, tmp_path):
        path = _write_snippet(tmp_path, """
PEX25D 1.0-rc1
UNITS LENGTH um GRID 0.001
METAL M1 Z_OFFSETS 1.0 1.2
METAL M2 Z_OFFSETS 1.5 1.8
VIA V1 CONNECTS M2 M1
DIELECTRIC_BACKGROUND air PERMITTIVITY 1.0
""")
        with pytest.raises(C25DParseError, match="wrong order"):
            parse_c25d(str(path))


class TestC25DDraftSyntaxIsRejected:
    BODY = ("GROUND_PLANE SUB Z_OFFSETS -0.1 0.0\nMETAL M1 Z_OFFSETS 1.0 1.2\n"
            "DIELECTRIC_BACKGROUND air PERMITTIVITY 1.0\n")

    def test_c25d_header(self, tmp_path):
        path = _write_snippet(tmp_path, "C25D 1.0\nUNITS LENGTH um GRID 0.001\n" + self.BODY)
        with pytest.raises(C25DParseError, match="C25D draft files are not read"):
            parse_c25d(str(path))

    def test_units_without_grid(self, tmp_path):
        path = _write_snippet(tmp_path, "PEX25D 1.0-rc1\nUNITS LENGTH um\n" + self.BODY)
        with pytest.raises(C25DParseError, match="UNITS LENGTH <unit> GRID <value>"):
            parse_c25d(str(path))

    def test_dielectric_with_absolute_heights(self, tmp_path):
        path = _write_snippet(tmp_path, "PEX25D 1.0-rc1\nUNITS LENGTH um GRID 0.001\n"
                              "GROUND_PLANE SUB Z_OFFSETS -0.1 0.0\nMETAL M1 Z_OFFSETS 1.0 1.2\n"
                              "DIELECTRIC_SIMPLE ox Z_OFFSETS 0.0 1.0 PERMITTIVITY 3.9 WRAPS M1\n"
                              "DIELECTRIC_BACKGROUND air PERMITTIVITY 1.0\n")
        with pytest.raises(C25DParseError, match="BETWEEN <below> <above>"):
            parse_c25d(str(path))

    def test_via_with_absolute_heights(self, tmp_path):
        path = _write_snippet(tmp_path, "PEX25D 1.0-rc1\nUNITS LENGTH um GRID 0.001\n"
                              "METAL M1 Z_OFFSETS 1.0 1.2\nVIA V1 Z_OFFSETS 1.2 1.5\n"
                              "DIELECTRIC_BACKGROUND air PERMITTIVITY 1.0\n")
        with pytest.raises(C25DParseError, match="VIA <name> CONNECTS"):
            parse_c25d(str(path))


class TestMalformedPex25d:
    HEADER = "PEX25D 1.0-rc1\nUNITS LENGTH um GRID 0.001\nGROUND_PLANE gnd Z_OFFSETS -0.1 0.0\n" \
             "METAL M1 Z_OFFSETS 1.0 1.2\n"

    def test_between_unknown_profile(self, tmp_path):
        path = _write_snippet(tmp_path, self.HEADER
                              + "DIELECTRIC_SIMPLE ox WRAPS gnd PERMITTIVITY 3.9 BETWEEN gnd M9\n"
                              + "DIELECTRIC_BACKGROUND air PERMITTIVITY 1.0\n")
        with pytest.raises(C25DParseError, match="BETWEEN references 'M9'"):
            parse_c25d(str(path))

    def test_between_inverted_range(self, tmp_path):
        path = _write_snippet(tmp_path, self.HEADER
                              + "DIELECTRIC_SIMPLE ox WRAPS M1 PERMITTIVITY 3.9 BETWEEN M1 gnd\n"
                              + "DIELECTRIC_BACKGROUND air PERMITTIVITY 1.0\n")
        with pytest.raises(C25DParseError, match="empty or inverted"):
            parse_c25d(str(path))

    def test_units_with_bad_grid_clause(self, tmp_path):
        path = _write_snippet(tmp_path, "PEX25D 1.0\nUNITS LENGTH um STEP 0.001\n"
                              "DIELECTRIC_BACKGROUND air PERMITTIVITY 1.0\n")
        with pytest.raises(C25DParseError, match="UNITS LENGTH"):
            parse_c25d(str(path))


class TestConverterAcceptsOpenRcxFiles:
    @pytest.mark.parametrize("path", [OVER_PATH, UNDER_PATH], ids=["over", "under"])
    def test_converts(self, tmp_path, path):
        result = subprocess.run(
            [sys.executable, str(FASTERCAP_SRC_DIR / "C25D2FasterCap.py"),
             str(path), str(tmp_path / "out")],
            capture_output=True, text=True,
        )
        assert result.returncode == 0, result.stderr
        assert list((tmp_path / "out").glob("*.lst"))
