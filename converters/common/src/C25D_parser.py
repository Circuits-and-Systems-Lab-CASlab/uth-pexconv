#!/usr/bin/python
import shlex

# Reads PEX25D 1.0 files (the earlier C25D draft syntax is not accepted):
#   PEX25D <version>
#   UNITS LENGTH <unit> GRID <value>
#   META <key> <value>
#   GROUND_PLANE <name> Z_OFFSETS <zlow> <zhigh>
#   METAL <name> Z_OFFSETS <zlow> <zhigh>
#   VIA <name> CONNECTS <below> <above>
#   DIELECTRIC_SIMPLE <name> WRAPS <name> PERMITTIVITY <k> BETWEEN <below> <above>
#   DIELECTRIC_CONFORMAL <name> WRAPS <name> PERMITTIVITY <k> \
#       THICKNESS_OVER_WRAPPED <t> THICKNESS_BESIDE_WRAPPED <t> THICKNESS_ON_FIELD <t>
#   DIELECTRIC_BACKGROUND <name> PERMITTIVITY <k>
#   CONDUCTOR <shortname> <net>
#   BOX CONDUCTOR <shortname> LAYER <layer> LL <x> <y> UR <x> <y>
#   POLYGON CONDUCTOR <shortname> LAYER <layer> OUTER <x> <y> ... [HOLE <x> <y> ...]
#   RESISTANCE ... / TERMINAL ...   (read and kept, not used by the converters)
#   DOMAIN_MARGIN X <x> Y <y> Z <z>   or   DOMAIN_BOX LL <x> <y> <z> UR <x> <y> <z>
# Comments run from an unquoted '#' to the end of the line; a trailing '\'
# (after the comment is removed) continues a record onto the next line.
# A via fills the gap from the top of <below> to the bottom of <above>; a simple
# dielectric spans from the bottom of <below> to the bottom of <above>; a
# conformal film spans from the bottom of what it wraps to
# max(top + THICKNESS_OVER_WRAPPED, bottom + THICKNESS_ON_FIELD). The parser
# resolves all three to explicit (zlow, zhigh) ranges. The lateral shape of a
# conformal film depends on the conductors it wraps; scene.wrap_chain() gives
# what a converter needs to build it.
#
# NOT YET SUPPORTED - raises NotImplementedError, on purpose:
#   DIELECTRIC_SIDEWALL

class C25DParseError(Exception):
    def __init__(self, message: str, line_number: int, line_text: str):
        self.line_number = line_number
        self.line_text = line_text
        super().__init__(f"line {line_number}: {message}\n  > {line_text}")


class GroundPlane:
    def __init__(self, name: str, zlow: float, zhigh: float):
        self.name = name
        self.zlow = zlow
        self.zhigh = zhigh

    def contains_z(self, z: float) -> bool:
        return self.zlow <= z <= self.zhigh


class Layer:
    #  A METAL or VIA layer: name and a Z range. Layers, VIAs, and
    # dielectric profile names all share one namespace per the PEX25D spec.
    def __init__(self, name: str, kind: str, zlow: float, zhigh: float):
        self.name = name
        self.kind = kind  # "METAL" or "VIA"
        self.zlow = zlow
        self.zhigh = zhigh


class DielectricProfile:
    def __init__(self, name: str, kind: str, permittivity: float,
                 zlow: float = None, zhigh: float = None, wraps: str = None,
                 between: tuple = None, thickness_over: float = 0.0,
                 thickness_beside: float = 0.0, thickness_on_field: float = 0.0):
        self.name = name
        self.kind = kind  # "SIMPLE", "CONFORMAL" or "BACKGROUND"
        self.permittivity = permittivity
        self.zlow = zlow
        self.zhigh = zhigh
        self.wraps = wraps
        # (below, above) profile names of the BETWEEN clause, None otherwise
        self.between = between
        # CONFORMAL only: THICKNESS_OVER/BESIDE_WRAPPED and THICKNESS_ON_FIELD
        self.thickness_over = thickness_over
        self.thickness_beside = thickness_beside
        self.thickness_on_field = thickness_on_field

    def contains_z(self, z: float) -> bool:
        if self.kind == "BACKGROUND":
            return True
        return self.zlow <= z <= self.zhigh


class BoxShape:
    kind = "BOX"

    def __init__(self, layer_name: str, llx: float, lly: float, urx: float, ury: float):
        self.layer_name = layer_name
        self.llx = llx
        self.lly = lly
        self.urx = urx
        self.ury = ury


class PolygonShape:
    # A polygon: an outer ring and optional holes, each a list of (x, y)
    # vertices, implicitly closed. llx/lly/urx/ury are the bounding box, which
    # is what domain resolution needs; a converter that builds geometry must
    # use the rings, never the bounding box.
    kind = "POLYGON"

    def __init__(self, layer_name: str, outer: list, holes: list):
        self.layer_name = layer_name
        self.outer = outer
        self.holes = holes
        xs = [p[0] for p in outer]
        ys = [p[1] for p in outer]
        self.llx, self.lly, self.urx, self.ury = min(xs), min(ys), max(xs), max(ys)

    def rings(self):
        return [self.outer] + list(self.holes)

    def non_manhattan_edge(self):
        """The first edge that is not axis-parallel, as ((x0, y0), (x1, y1)),
        or None when the polygon is Manhattan."""
        for ring in self.rings():
            for k, p0 in enumerate(ring):
                p1 = ring[(k + 1) % len(ring)]
                if p0[0] != p1[0] and p0[1] != p1[1]:
                    return p0, p1
        return None


class Conductor:
    def __init__(self, shortname: str, net: str):
        self.shortname = shortname
        self.net = net
        self.shapes = []  # list of BoxShape and PolygonShape, in file order


class WrapChain:
    # The WRAPS chain of a dielectric, down to the conductive profile (ground
    # plane, METAL or VIA) at its bottom:
    #   depth   1 for a film on a conductive profile, +1 per film in between;
    #           where dielectrics overlap, the smallest depth wins
    #   root    name of that conductive profile
    #   lateral sum of THICKNESS_BESIDE_WRAPPED along the chain
    #   over    sum of THICKNESS_OVER_WRAPPED along the chain
    def __init__(self, depth: int, root: str, lateral: float, over: float):
        self.depth = depth
        self.root = root
        self.lateral = lateral
        self.over = over


class Domain:
    def __init__(self):
        self.margin = None  # (x, y, z) or None
        self.box = None     # (llx, lly, llz, urx, ury, urz) or None


class C25DScene:
    def __init__(self):
        self.format = None            # "PEX25D", from the header record
        self.version = None
        self.length_unit = None
        self.grid = None              # UNITS ... GRID <value>
        self.metadata = {}
        self.ground_planes = []       # list of GroundPlane
        self.layers = {}              # name -> Layer
        self.dielectrics = []         # list of DielectricProfile, in file order
        self.background = None        # the one DielectricProfile with kind="BACKGROUND"
        self.conductors = {}          # shortname -> Conductor
        self.resistances = []         # RESISTANCE records, as token lists
        self.terminals = []           # TERMINAL records, as token lists
        self.domain = Domain()
        self._profile_names = set()   # METAL/VIA/DIELECTRIC namespace, for uniqueness checks

    def dielectric(self, name: str):
        for dielectric in self.dielectrics:
            if dielectric.name == name:
                return dielectric
        return None

    def wrap_chain(self, name: str) -> WrapChain:
        # Depth, root and accumulated thicknesses of a dielectric's WRAPS
        # chain. The parser only accepts WRAPS of an earlier declared profile,
        # so the chain always ends on a conductive profile and has no cycles.
        dielectric = self.dielectric(name)
        beside = dielectric.thickness_beside if dielectric.kind == "CONFORMAL" else 0.0
        over = dielectric.thickness_over if dielectric.kind == "CONFORMAL" else 0.0
        wrapped = self.dielectric(dielectric.wraps)
        if wrapped is None:
            return WrapChain(1, dielectric.wraps, beside, over)
        outer = self.wrap_chain(wrapped.name)
        return WrapChain(outer.depth + 1, outer.root, outer.lateral + beside, outer.over + over)

    def has_polygons(self) -> bool:
        return any(shape.kind == "POLYGON"
                   for conductor in self.conductors.values() for shape in conductor.shapes)

    def has_conformal_dielectrics(self) -> bool:
        return any(d.kind == "CONFORMAL" for d in self.dielectrics)

    def epsilon_at(self, x: float, y: float, z: float) -> float:
        candidate = None
        for dielectric in self.dielectrics:
            if dielectric.kind == "SIMPLE" and dielectric.contains_z(z):
                candidate = dielectric 
        if candidate is not None:
            return candidate.permittivity
        return self.background.permittivity

    def is_inside_ground_plane(self, z: float) -> bool:
        return any(gp.contains_z(z) for gp in self.ground_planes)


def _tokenize_line(line: str) -> list:
    lexer = shlex.shlex(line, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = "#"
    return list(lexer)


def _strip_comment(line: str):
    # Remove an unquoted '#' comment; report whether a trailing '\\'
    # continues the record onto the next line.
    out = []
    quoted = False
    for char in line:
        if char == '"':
            quoted = not quoted
        elif char == "#" and not quoted:
            break
        out.append(char)
    text = "".join(out).rstrip()
    if text.endswith("\\"):
        return text[:-1], True
    return text, False


def _logical_records(raw_lines: list):
    # (line number of the first physical line, joined text) per record.
    # A comment line ending in '\\' does not continue: the comment is removed
    # first, as in the PEX25D reader.
    pending = []
    start = 0
    for number, raw in enumerate(raw_lines, start=1):
        text, continued = _strip_comment(raw.rstrip("\n"))
        if not pending:
            start = number
        pending.append(text)
        if continued:
            continue
        yield start, " ".join(pending)
        pending = []
    if pending:
        yield start, " ".join(pending)


def _read_ring(tokens: list, start: int, keyword: str, line_number: int, line_text: str):
    #Read x y pairs from tokens[start:] up to the next HOLE or the end.
    # Returns (vertices, next index)
    end = start
    while end < len(tokens) and tokens[end] != "HOLE":
        end += 1
    values = tokens[start:end]
    if len(values) % 2 != 0:
        raise C25DParseError(f"POLYGON {keyword}: odd number of coordinates",
                             line_number, line_text)
    try:
        numbers = [float(v) for v in values]
    except ValueError as exc:
        raise C25DParseError(f"POLYGON {keyword}: {exc}", line_number, line_text) from exc
    ring = list(zip(numbers[0::2], numbers[1::2]))
    if len(ring) > 1 and ring[0] == ring[-1]:
        ring.pop()  # rings are implicitly closed
    if len(ring) < 3:
        raise C25DParseError(
            f"POLYGON {keyword}: a ring needs at least three vertices, found {len(ring)}",
            line_number, line_text)
    return ring, end


def _require_unique_profile_name(scene: C25DScene, name: str, line_number: int, line_text: str):
    if name in scene._profile_names:
        raise C25DParseError(
            f"name '{name}' is declared more than once "
            "(METAL, VIA, and DIELECTRIC names share one namespace)",
            line_number, line_text,
        )
    scene._profile_names.add(name)


def _profile_extent(scene: C25DScene, name: str):
    # (zlow, zhigh) of a GROUND_PLANE, METAL, VIA or a previously declared
    # DIELECTRIC_SIMPLE/DIELECTRIC_CONFORMAL, or None.
    for ground_plane in scene.ground_planes:
        if ground_plane.name == name:
            return ground_plane.zlow, ground_plane.zhigh
    if name in scene.layers:
        return scene.layers[name].zlow, scene.layers[name].zhigh
    for dielectric in scene.dielectrics:
        if dielectric.name == name and dielectric.kind in ("SIMPLE", "CONFORMAL"):
            return dielectric.zlow, dielectric.zhigh
    return None


def _profile_bottom(scene: C25DScene, name: str, line_number: int, line_text: str) -> float:
    # Bottom face (lowest z) of a profile named in a PEX25D BETWEEN clause.
    extent = _profile_extent(scene, name)
    if extent is None:
        raise C25DParseError(
            f"BETWEEN references '{name}', which has not been declared "
            "(it must be a previously-defined GROUND_PLANE, METAL, VIA, "
            "DIELECTRIC_SIMPLE or DIELECTRIC_CONFORMAL profile)",
            line_number, line_text,
        )
    return extent[0]


def parse_c25d(path: str) -> C25DScene:
    scene = C25DScene()

    with open(path, encoding="utf-8") as f:
        raw_lines = f.readlines()

    for line_number, raw_line in _logical_records(raw_lines):
        tokens = _tokenize_line(raw_line)
        if not tokens:
            continue

        keyword = tokens[0]

        if keyword == "PEX25D":
            if len(tokens) != 2:
                raise C25DParseError("expected: PEX25D <version>", line_number, raw_line)
            scene.format = keyword
            scene.version = tokens[1]

        elif keyword == "C25D":
            raise C25DParseError(
                "C25D draft files are not read - this parser reads PEX25D files "
                "(header 'PEX25D <version>')",
                line_number, raw_line,
            )

        elif keyword == "UNITS":
            if len(tokens) != 5 or tokens[1] != "LENGTH" or tokens[3] != "GRID":
                raise C25DParseError(
                    "expected: UNITS LENGTH <unit> GRID <value>", line_number, raw_line
                )
            scene.length_unit = tokens[2]
            scene.grid = float(tokens[4])

        elif keyword == "META":
            if len(tokens) < 3:
                raise C25DParseError("expected: META <key> <value>", line_number, raw_line)
            scene.metadata[tokens[1]] = " ".join(tokens[2:])

        elif keyword == "GROUND_PLANE":
            if len(tokens) != 5 or tokens[2] != "Z_OFFSETS":
                raise C25DParseError(
                    "expected: GROUND_PLANE <name> Z_OFFSETS <zlow> <zhigh>",
                    line_number, raw_line,
                )
            name, zlow, zhigh = tokens[1], float(tokens[3]), float(tokens[4])
            # The ground plane is a profile too: dielectrics may WRAPS it and
            # name it in BETWEEN (PEX25D), so it shares the profile namespace.
            _require_unique_profile_name(scene, name, line_number, raw_line)
            scene.ground_planes.append(GroundPlane(name, zlow, zhigh))

        elif keyword == "METAL":
            # METAL <name> Z_OFFSETS <zlow> <zhigh>
            if len(tokens) != 5 or tokens[2] != "Z_OFFSETS":
                raise C25DParseError(
                    "expected: METAL <name> Z_OFFSETS <zlow> <zhigh>",
                    line_number, raw_line,
                )
            name, zlow, zhigh = tokens[1], float(tokens[3]), float(tokens[4])
            _require_unique_profile_name(scene, name, line_number, raw_line)
            scene.layers[name] = Layer(name, "METAL", zlow, zhigh)

        elif keyword == "VIA":
            # VIA <name> CONNECTS <below> <above>
            # The via fills the gap from the top of <below> to the bottom of <above>.
            if len(tokens) != 5 or tokens[2] != "CONNECTS":
                raise C25DParseError(
                    "expected: VIA <name> CONNECTS <below> <above>",
                    line_number, raw_line,
                )
            name, below_name, above_name = tokens[1], tokens[3], tokens[4]
            for endpoint in (below_name, above_name):
                if endpoint not in scene.layers:
                    raise C25DParseError(
                        f"VIA CONNECTS '{endpoint}', which has not been declared "
                        "(it must be a previously-defined METAL or VIA)",
                        line_number, raw_line,
                    )
            zlow = scene.layers[below_name].zhigh
            zhigh = scene.layers[above_name].zlow
            if zhigh <= zlow:
                raise C25DParseError(
                    f"VIA CONNECTS {below_name} {above_name}: the endpoints are in "
                    f"the wrong order or touch ({zlow} .. {zhigh}) - the top of "
                    f"'{below_name}' must lie below the bottom of '{above_name}'",
                    line_number, raw_line,
                )
            _require_unique_profile_name(scene, name, line_number, raw_line)
            scene.layers[name] = Layer(name, "VIA", zlow, zhigh)

        elif keyword == "DIELECTRIC_SIMPLE":
            # DIELECTRIC_SIMPLE <name> WRAPS <name> PERMITTIVITY <k> BETWEEN <below> <above>
            if (len(tokens) != 9 or tokens[2] != "WRAPS"
                    or tokens[4] != "PERMITTIVITY" or tokens[6] != "BETWEEN"):
                raise C25DParseError(
                    "expected: DIELECTRIC_SIMPLE <name> WRAPS <name> "
                    "PERMITTIVITY <k> BETWEEN <below> <above>",
                    line_number, raw_line,
                )
            name = tokens[1]
            wraps = tokens[3]
            permittivity = float(tokens[5])
            between = (tokens[7], tokens[8])
            # Bottom of <below> to bottom of <above>, per the PEX25D spec.
            zlow = _profile_bottom(scene, tokens[7], line_number, raw_line)
            zhigh = _profile_bottom(scene, tokens[8], line_number, raw_line)
            if zhigh <= zlow:
                raise C25DParseError(
                    f"BETWEEN {tokens[7]} {tokens[8]} gives an empty or "
                    f"inverted Z range ({zlow} .. {zhigh}) - the bottom of "
                    f"'{tokens[8]}' must lie above the bottom of '{tokens[7]}'",
                    line_number, raw_line,
                )
            _require_unique_profile_name(scene, name, line_number, raw_line)
            if wraps not in scene._profile_names:
                raise C25DParseError(
                    f"WRAPS references '{wraps}', which has not been declared "
                    "(WRAPS must reference a previously-defined METAL, VIA, "
                    "or DIELECTRIC profile)",
                    line_number, raw_line,
                )
            scene.dielectrics.append(
                DielectricProfile(name, "SIMPLE", permittivity, zlow, zhigh, wraps, between)
            )

        elif keyword == "DIELECTRIC_CONFORMAL":
            # DIELECTRIC_CONFORMAL <name> WRAPS <name> PERMITTIVITY <k>
            #   THICKNESS_OVER_WRAPPED <t> THICKNESS_BESIDE_WRAPPED <t> THICKNESS_ON_FIELD <t>
            if (len(tokens) != 12 or tokens[2] != "WRAPS" or tokens[4] != "PERMITTIVITY"
                    or tokens[6] != "THICKNESS_OVER_WRAPPED"
                    or tokens[8] != "THICKNESS_BESIDE_WRAPPED"
                    or tokens[10] != "THICKNESS_ON_FIELD"):
                raise C25DParseError(
                    "expected: DIELECTRIC_CONFORMAL <name> WRAPS <name> PERMITTIVITY <k> "
                    "THICKNESS_OVER_WRAPPED <t> THICKNESS_BESIDE_WRAPPED <t> "
                    "THICKNESS_ON_FIELD <t>",
                    line_number, raw_line,
                )
            name, wraps = tokens[1], tokens[3]
            permittivity = float(tokens[5])
            over, beside, on_field = float(tokens[7]), float(tokens[9]), float(tokens[11])
            if min(over, beside, on_field) < 0:
                raise C25DParseError("conformal thicknesses must not be negative",
                                     line_number, raw_line)
            if wraps not in scene._profile_names or (
                    scene.background is not None and wraps == scene.background.name):
                raise C25DParseError(
                    f"WRAPS references '{wraps}', which has not been declared "
                    "(WRAPS must reference a previously-defined GROUND_PLANE, "
                    "METAL, VIA, or DIELECTRIC profile)",
                    line_number, raw_line,
                )
            wrapped = _profile_extent(scene, wraps)
            # From the bottom of what it wraps; THICKNESS_ON_FIELD is measured
            # up from that bottom too, so the film may reach higher on the field.
            zlow = wrapped[0]
            zhigh = max(wrapped[1] + over, wrapped[0] + on_field)
            _require_unique_profile_name(scene, name, line_number, raw_line)
            scene.dielectrics.append(
                DielectricProfile(name, "CONFORMAL", permittivity, zlow, zhigh, wraps,
                                  thickness_over=over, thickness_beside=beside,
                                  thickness_on_field=on_field)
            )

        elif keyword == "DIELECTRIC_SIDEWALL":
            raise NotImplementedError(
                f"line {line_number}: {keyword} is not yet supported by C25D_parser.py "
                f"(it is not part of PEX25D 1.0).\n  > {raw_line.strip()}"
            )

        elif keyword in ("RESISTANCE", "TERMINAL"):
            # Not used by the capacitance converters; kept so nothing is lost.
            if len(tokens) < 2:
                raise C25DParseError(f"empty {keyword} record", line_number, raw_line)
            (scene.resistances if keyword == "RESISTANCE" else scene.terminals).append(tokens)

        elif keyword == "DIELECTRIC_BACKGROUND":
            # DIELECTRIC_BACKGROUND <name> PERMITTIVITY <k>
            if len(tokens) != 4 or tokens[2] != "PERMITTIVITY":
                raise C25DParseError(
                    "expected: DIELECTRIC_BACKGROUND <name> PERMITTIVITY <k>",
                    line_number, raw_line,
                )
            if scene.background is not None:
                raise C25DParseError(
                    "a second DIELECTRIC_BACKGROUND was declared - exactly "
                    f"one is required (first was '{scene.background.name}')",
                    line_number, raw_line,
                )
            name = tokens[1]
            permittivity = float(tokens[3])
            _require_unique_profile_name(scene, name, line_number, raw_line)
            profile = DielectricProfile(name, "BACKGROUND", permittivity)
            scene.dielectrics.append(profile)
            scene.background = profile

        elif keyword == "CONDUCTOR":
            if len(tokens) != 3:
                raise C25DParseError(
                    "expected: CONDUCTOR <shortname> <net>", line_number, raw_line
                )
            shortname, net = tokens[1], tokens[2]
            if shortname in scene.conductors:
                raise C25DParseError(
                    f"conductor '{shortname}' is declared more than once",
                    line_number, raw_line,
                )
            scene.conductors[shortname] = Conductor(shortname, net)

        elif keyword == "BOX":
            # BOX CONDUCTOR <shortname> LAYER <layer_name> LL <x> <y> UR <x> <y>
            if (len(tokens) != 11 or tokens[1] != "CONDUCTOR" or tokens[3] != "LAYER"
                    or tokens[5] != "LL" or tokens[8] != "UR"):
                raise C25DParseError(
                    "expected: BOX CONDUCTOR <shortname> LAYER <layer_name> "
                    "LL <x> <y> UR <x> <y>",
                    line_number, raw_line,
                )
            shortname, layer_name = tokens[2], tokens[4]
            llx, lly = float(tokens[6]), float(tokens[7])
            urx, ury = float(tokens[9]), float(tokens[10])
            if shortname not in scene.conductors:
                raise C25DParseError(
                    f"BOX references conductor '{shortname}', which has not "
                    "been declared with a CONDUCTOR record",
                    line_number, raw_line,
                )
            if layer_name not in scene.layers:
                raise C25DParseError(
                    f"BOX references LAYER '{layer_name}', which has not "
                    "been declared with a METAL or VIA record",
                    line_number, raw_line,
                )
            scene.conductors[shortname].shapes.append(
                BoxShape(layer_name, llx, lly, urx, ury)
            )

        elif keyword == "POLYGON":
            # POLYGON CONDUCTOR <shortname> LAYER <layer> OUTER <x> <y> ... [HOLE <x> <y> ...]
            if (len(tokens) < 6 or tokens[1] != "CONDUCTOR" or tokens[3] != "LAYER"
                    or tokens[5] != "OUTER"):
                raise C25DParseError(
                    "expected: POLYGON CONDUCTOR <shortname> LAYER <layer_name> "
                    "OUTER <x> <y> ... [HOLE <x> <y> ...]",
                    line_number, raw_line,
                )
            shortname, layer_name = tokens[2], tokens[4]
            if shortname not in scene.conductors:
                raise C25DParseError(
                    f"POLYGON references conductor '{shortname}', which has not "
                    "been declared with a CONDUCTOR record",
                    line_number, raw_line,
                )
            if layer_name not in scene.layers:
                raise C25DParseError(
                    f"POLYGON references LAYER '{layer_name}', which has not "
                    "been declared with a METAL or VIA record",
                    line_number, raw_line,
                )
            outer, index = _read_ring(tokens, 6, "OUTER", line_number, raw_line)
            holes = []
            while index < len(tokens):
                hole, index = _read_ring(tokens, index + 1, "HOLE", line_number, raw_line)
                holes.append(hole)
            scene.conductors[shortname].shapes.append(PolygonShape(layer_name, outer, holes))

        elif keyword == "DOMAIN_MARGIN":
            # DOMAIN_MARGIN X <xmargin> Y <ymargin> Z <zmargin>
            if (len(tokens) != 7 or tokens[1] != "X" or tokens[3] != "Y" or tokens[5] != "Z"):
                raise C25DParseError(
                    "expected: DOMAIN_MARGIN X <xmargin> Y <ymargin> Z <zmargin>",
                    line_number, raw_line,
                )
            xmargin, ymargin, zmargin = float(tokens[2]), float(tokens[4]), float(tokens[6])
            scene.domain.margin = (xmargin, ymargin, zmargin)

        elif keyword == "DOMAIN_BOX":
            # DOMAIN_BOX LL <x> <y> <z> UR <x> <y> <z>
            if len(tokens) != 9 or tokens[1] != "LL" or tokens[5] != "UR":
                raise C25DParseError(
                    "expected: DOMAIN_BOX LL <x> <y> <z> UR <x> <y> <z>",
                    line_number, raw_line,
                )
            llx, lly, llz = float(tokens[2]), float(tokens[3]), float(tokens[4])
            urx, ury, urz = float(tokens[6]), float(tokens[7]), float(tokens[8])
            scene.domain.box = (llx, lly, llz, urx, ury, urz)

        else:
            raise C25DParseError(f"unknown keyword '{keyword}'", line_number, raw_line)

    if scene.background is None:
        raise C25DParseError(
            "no DIELECTRIC_BACKGROUND declared - exactly one is required",
            line_number=len(raw_lines), line_text="(end of file)",
        )

    return scene