########################################################################
#
#  SheetMetalRoll.py
#
#  Rolled sheet metal shells (cylinders and truncated cones) and the
#  K-factor aware flat pattern ("unroll") of cylindrical and conical
#  sheet metal faces.
#
#  This program is free software; you can redistribute it and/or
#  modify it under the terms of the GNU Lesser General Public
#  License as published by the Free Software Foundation; either
#  version 2 of the License, or (at your option) any later version.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU Lesser General Public
#  License along with this program; if not, write to the Free Software
#  Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston,
#  MA 02110-1301, USA.
#
#
########################################################################

"""Rolled sheet metal.

A rolled part is a sheet that is bent around a single axis into a
cylinder or a truncated cone (frustum).  Unlike a regular bend there is
no flat face next to the curved one, so the regular unfolders, which
need a flat root face, cannot flatten it.

The math is the usual one for rolling: the length of the blank is the
length of the neutral surface, which lies at ``K * thickness`` from the
inside of the sheet.  For a cone the blank is an annular sector whose
radii are the slant distances of the neutral surface to its apex.
"""

import math
import os

import FreeCAD
import Part
from FreeCAD import Matrix, Placement, Rotation, Vector

import SheetMetalTools

icons_path = SheetMetalTools.icons_path
panels_path = SheetMetalTools.panels_path

translate = FreeCAD.Qt.translate

# IMPORTANT: please remember to change the element map version in case
# of any changes in modeling logic.
smElementMapVersion = "sm1."

roll_types = ["Cylinder", "Cone"]
define_by_types = ["Seam gap", "Rolled angle"]
diameter_references = ["Inside", "Mean", "Outside"]
_reference_offset = {"Inside": 0.0, "Mean": 0.5, "Outside": 1.0}

eps = 1e-7
# Number of samples used to map a free-form edge to the flat pattern.
_SAMPLES = 64


class RollException(Exception):
    pass


###################################################################################################
# Rolled shell geometry
###################################################################################################

def _profileLines(type_, diameter, topDiameter, height, thickness, reference):
    """Return the inner and outer generator lines of the shell.

    The lines are given as ((r0, z0), (r1, z1)) in the (radius, axial)
    half plane.  The reference line runs from the bottom diameter at
    z = 0 to the top diameter at z = height, and the sheet edges are
    square to the sheet, as they are on a blank that is cut flat and
    then rolled.
    """
    r0 = diameter / 2.0
    r1 = r0 if type_ == "Cylinder" else topDiameter / 2.0
    length = math.hypot(r1 - r0, height)
    if length < eps:
        raise RollException("The height of the roll must be greater than zero")
    # Unit vector along the generator and its outward normal.
    gr, gz = (r1 - r0) / length, height / length
    nr, nz = gz, -gr
    shift = -_reference_offset[reference] * thickness
    inner = ((r0 + shift * nr, shift * nz), (r1 + shift * nr, height + shift * nz))
    outer = tuple((r + thickness * nr, z + thickness * nz) for r, z in inner)
    if min(inner[0][0], inner[1][0]) <= eps:
        raise RollException("The inside diameter of the roll must be greater than zero")
    return inner, outer


def neutralRadius(insideRadius, thickness, kfactor):
    return insideRadius + kfactor * thickness


def _sweepAngle(inner, outer, angle, gap, kfactor):
    neutral_r0 = inner[0][0] + kfactor * (outer[0][0] - inner[0][0])
    if gap > 0.0 and neutral_r0 <= eps:
        raise RollException("The seam gap needs a profile start away from the axis")
    gap_angle = math.degrees(gap / neutral_r0) if gap > 0.0 else 0.0
    sweep = min(angle, 360.0) - gap_angle
    if sweep <= 0.0:
        raise RollException("The seam gap is larger than the rolled length")
    return sweep


def sketchRollProfile(sketch):
    """Read a roll profile from a sketch.

    The profile is an open chain of straight lines.  The roll axis is
    the first construction line of the sketch, or the sketch's vertical
    axis when there is none.

    Returns (list of (r, z) points, Placement of the roll frame): the
    frame's Z axis is the roll axis and its XZ plane is the sketch plane,
    with +X on the side of the profile.
    """
    placement = sketch.Placement
    rotation = placement.Rotation
    axis_point = axis_dir = None
    for i, geo in enumerate(sketch.Geometry):
        if isinstance(geo, Part.LineSegment) and sketch.getConstruction(i):
            axis_point = placement.multVec(geo.StartPoint)
            axis_dir = rotation.multVec(geo.EndPoint - geo.StartPoint)
            break
    if axis_point is None:
        axis_point = placement.Base
        axis_dir = rotation.multVec(Vector(0, 1, 0))
    if axis_dir.Length < eps:
        raise RollException("The roll axis has zero length")
    axis_dir = Vector(axis_dir).normalize()
    edges = sketch.Shape.Edges
    if not edges:
        raise RollException("The sketch has no profile")
    for edge in edges:
        if edge.Curve.TypeId != "Part::GeomLine":
            raise RollException("Only straight lines are supported in a roll profile")
    chains = Part.sortEdges(edges)
    if len(chains) != 1:
        raise RollException("The roll profile must be one connected chain of lines")
    wire = Part.Wire(chains[0])
    if wire.isClosed():
        raise RollException("The roll profile must be open")
    vertexes = [v.Point for v in wire.OrderedVertexes]

    # Start the profile at the end drawn first, so bend numbers follow
    # the sketch whatever order the chain is sorted in.
    def firstEdgeAt(point):
        return min(i for i, e in enumerate(edges)
                   if any(v.Point.distanceToPoint(point) < 1e-7 for v in e.Vertexes))
    if firstEdgeAt(vertexes[-1]) < firstEdgeAt(vertexes[0]):
        vertexes.reverse()
    # Merge collinear lines so a straight run gives one face.
    points3d = [vertexes[0]]
    for i in range(1, len(vertexes) - 1):
        a = (vertexes[i] - points3d[-1])
        b = (vertexes[i + 1] - vertexes[i])
        if a.cross(b).Length > 1e-9 * a.Length * b.Length:
            points3d.append(vertexes[i])
    points3d.append(vertexes[-1])
    normal = rotation.multVec(Vector(0, 0, 1))
    x_dir = normal.cross(axis_dir)
    radii = [(p - axis_point).dot(x_dir) for p in points3d]
    if sum(radii) < 0.0:
        x_dir = -x_dir
        radii = [-r for r in radii]
    if min(radii) < -1e-6:
        raise RollException("The roll profile must lie on one side of the axis")
    # Turn towards the sketch normal (towards the viewer of the sketch).
    if axis_dir.cross(x_dir).dot(normal) < 0.0:
        axis_dir = -axis_dir
    points = [(r, (p - axis_point).dot(axis_dir)) for r, p in zip(radii, points3d)]
    frame = Placement(axis_point, Rotation(x_dir, axis_dir.cross(x_dir), axis_dir, "ZXY"))
    return points, frame


def _vec2(p, q):
    return (q[0] - p[0], q[1] - p[1])


def _dot2(a, b):
    return a[0] * b[0] + a[1] * b[1]


def _add2(p, v, k=1.0):
    return (p[0] + k * v[0], p[1] + k * v[1])


def _len2(v):
    return math.hypot(v[0], v[1])


class RollGeometry:
    """Rolled sheet built from a reference profile in the (r, z) half plane.

    The profile is an open polyline; every corner gets a bend whose
    inside radius is ``radius`` (as Make Wall does), with concentric
    inside and outside arcs.  ``radii`` gives the inside radius of single
    bends, one entry per corner of ``points`` in their order: a negative
    entry, or a missing one, uses ``radius``.  The profile is revolved around the Z axis
    of ``frame`` from ``start`` degrees by ``sweep`` degrees.
    """

    def __init__(self, points, thickness, reference="Inside", radius=0.0, angle=360.0,
                 gap=0.0, kfactor=0.5, frame=None, startMode="centred", reversed_=False,
                 radii=None):
        if thickness <= eps:
            raise RollException("The thickness must be greater than zero")
        if radius < 0.0:
            raise RollException("The bend radius can not be negative")
        self.thickness = thickness
        self.radius = radius
        self.frame = frame if frame is not None else Placement()
        points = [tuple(p) for p in points]
        if len(points) < 2:
            raise RollException("The roll profile needs at least one line")
        corners = len(points) - 2
        radii = list(radii or [])[:corners]
        radii += [-1.0] * (corners - len(radii))
        # Bend numbers (from 1) follow the order of the given profile.
        numbers = list(range(1, corners + 1))
        normals = self._normals(points)
        weight = sum(n[0] * _len2(_vec2(a, b))
                     for n, a, b in zip(normals, points[:-1], points[1:]))
        if weight < 0.0:
            points.reverse()
            radii.reverse()
            numbers.reverse()
            normals = self._normals(points)
        self.radii = [r if r is not None and r >= 0.0 else radius for r in radii]
        self.bendNumbers = numbers
        self.points, self.normals = points, normals
        self.dirs = [(-n[1], n[0]) for n in normals]
        # Offsets of the inside (towards the axis) and outside surfaces.
        self.innerOffset = -_reference_offset[reference] * thickness
        self.outerOffset = self.innerOffset + thickness
        self._buildBends()
        self.inner = self._side(self.innerOffset)
        self.outer = self._side(self.outerOffset)
        for prim in self.inner + self.outer:
            if min(pt[0] for pt in prim[1:]) < -1e-6:
                raise RollException("The rolled sheet crosses the roll axis")
        r_in, r_out = self.inner[0][1][0], self.outer[0][1][0]
        # Neutral radius at the start of the profile, where the gap is measured.
        self.gapRadius = r_in + kfactor * (r_out - r_in)
        self.sweep = _sweepAngle([(r_in, 0)], [(r_out, 0)], angle, gap, kfactor)
        # Seam gap that results from the rolled angle.
        self.gap = math.radians(360.0 - self.sweep) * self.gapRadius
        if startMode == "centred":
            self.start = (360.0 - self.sweep) / 2.0 if self.sweep < 360.0 else 0.0
        else:
            self.start = -self.sweep if reversed_ else 0.0
        self.closed = self.sweep >= 360.0 - 1e-9

    @staticmethod
    def _normals(pts):
        normals = []
        for a, b in zip(pts[:-1], pts[1:]):
            v = _vec2(a, b)
            length = _len2(v)
            if length < eps:
                raise RollException("The roll profile has a zero length line")
            normals.append((v[1] / length, -v[0] / length))
        return normals

    def _buildBends(self):
        """Bend centre, centre offset and angle at every corner."""
        self.bends = []
        trims = [[0.0, 0.0] for _ in self.dirs]
        for i in range(1, len(self.points) - 1):
            da, db = self.dirs[i - 1], self.dirs[i]
            na, nb = self.normals[i - 1], self.normals[i]
            cross = da[0] * db[1] - da[1] * db[0]
            cosang = max(-1.0, min(1.0, _dot2(da, db)))
            angle = math.acos(cosang)
            if abs(cross) < 1e-12 and cosang > 0:
                self.bends.append(None)
                continue
            if cosang < -1.0 + 1e-9:
                raise RollException("The roll profile folds back on itself")
            # Left turns bend around the inside of the sheet.
            concaveInside = cross > 0.0
            radius = self.radii[i - 1]
            if concaveInside:
                dc = self.innerOffset - radius
            else:
                dc = self.outerOffset + radius
            p = self.points[i]
            a = _add2(p, na, dc)
            b = _add2(p, nb, dc)
            det = da[0] * db[1] - da[1] * db[0]
            t = ((b[0] - a[0]) * db[1] - (b[1] - a[1]) * db[0]) / det
            centre = _add2(a, da, t)
            trimA = abs(_dot2(_vec2(p, centre), da))
            trimB = abs(_dot2(_vec2(p, centre), db))
            trims[i - 1][1] = trimA
            trims[i][0] = trimB
            self.bends.append({"centre": centre, "dc": dc, "angle": angle,
                               "concaveInside": concaveInside, "index": i,
                               "radius": radius, "number": self.bendNumbers[i - 1]})
        for i, (t0, t1) in enumerate(trims):
            length = _len2(_vec2(self.points[i], self.points[i + 1]))
            if t0 + t1 > length + 1e-7:
                raise RollException(
                    "A line of the roll profile is too short for the bend radius")
        self.trims = trims

    def _side(self, offset):
        """Lines and arcs of the sheet surface at ``offset``."""
        prims = []
        current = _add2(self.points[0], self.normals[0], offset)
        for bend in self.bends:
            if bend is None:
                continue
            i = bend["index"]
            centre, dc = bend["centre"], bend["dc"]
            ta = _add2(centre, self.normals[i - 1], offset - dc)
            tb = _add2(centre, self.normals[i], offset - dc)
            if _len2(_vec2(current, ta)) > eps:
                prims.append(("L", current, ta))
            rho = abs(offset - dc)
            if rho > eps:
                bis = _add2(_vec2(centre, ta), _vec2(centre, tb))
                k = rho / _len2(bis)
                mid = _add2(centre, bis, k)
                prims.append(("A", ta, mid, tb))
            current = tb
        end = _add2(self.points[-1], self.normals[-1], offset)
        if _len2(_vec2(current, end)) > eps:
            prims.append(("L", current, end))
        return prims

    def realBends(self):
        """Bends of the profile, ordered by their number."""
        return sorted((b for b in self.bends if b is not None), key=lambda b: b["number"])

    def bendOfFace(self, face, tolerance=1e-4):
        """The bend whose inside or outside surface is ``face``, or None."""
        if isinstance(face.Surface, (Part.Plane, Part.Cylinder, Part.Cone)):
            return None
        local = face.transformed(self.localToShape().inverse())
        umin, umax, vmin, vmax = local.ParameterRange
        best, error = None, None
        for u, v in ((0.5, 0.5), (0.3, 0.7)):
            p = local.valueAt(umin + u * (umax - umin), vmin + v * (vmax - vmin))
            q = (math.hypot(p.x, p.y), p.z)
            for bend in self.bends:
                if bend is None:
                    continue
                d = _len2(_vec2(bend["centre"], q))
                e = min(abs(d - abs(self.innerOffset - bend["dc"])),
                        abs(d - abs(self.outerOffset - bend["dc"])))
                if error is None or e < error:
                    best, error = bend, e
        scale = max(1.0, max(abs(c) for p in self.points for c in p))
        return best if error is not None and error <= tolerance * scale else None

    def bendFaces(self, shape):
        """{bend number: [face names]} of the bends of ``shape``."""
        faces = {}
        for i, face in enumerate(shape.Faces):
            bend = self.bendOfFace(face)
            if bend is not None:
                faces.setdefault(bend["number"], []).append(f"Face{i + 1}")
        return faces

    @staticmethod
    def _edge(prim, reverse=False):
        pts = [Vector(p[0], 0.0, p[1]) for p in prim[1:]]
        if reverse:
            pts.reverse()
        if prim[0] == "L":
            return Part.LineSegment(pts[0], pts[1]).toShape()
        return Part.Arc(pts[0], pts[1], pts[2]).toShape()

    def localToShape(self):
        """Matrix from roll coordinates to shape coordinates."""
        rot = Placement(Vector(), Rotation(Vector(0, 0, 1), self.start))
        return self.frame.multiply(rot).toMatrix()

    def solid(self):
        edges = [self._edge(p) for p in self.inner]
        edges.append(Part.LineSegment(Vector(self.inner[-1][-1][0], 0, self.inner[-1][-1][1]),
                                      Vector(self.outer[-1][-1][0], 0, self.outer[-1][-1][1])
                                      ).toShape())
        edges += [self._edge(p, True) for p in reversed(self.outer)]
        edges.append(Part.LineSegment(Vector(self.outer[0][1][0], 0, self.outer[0][1][1]),
                                      Vector(self.inner[0][1][0], 0, self.inner[0][1][1])
                                      ).toShape())
        profile = Part.Face(Part.Wire(edges))
        shell = profile.revolve(Vector(), Vector(0, 0, 1), self.sweep)
        shell.transformShape(self.localToShape(), True)
        return shell

def smCreateRollFromSketch(sketch, thickness=1.0, angle=360.0, gap=0.0,
                           reference="Inside", kfactor=0.5, reversed_=False, radius=0.0,
                           radii=None):
    """Roll the profile of a sketch around its axis.

    The roll starts at the sketch plane and turns around the axis by the
    rolled angle, less the seam gap.  Corners get bends of inside radius
    ``radius``, or the radius ``radii`` gives for single bends.
    """
    return rollGeometryFromSketch(sketch, thickness, angle, gap, reference, kfactor,
                                  reversed_, radius, radii).solid()


def rollGeometryFromSketch(sketch, thickness=1.0, angle=360.0, gap=0.0, reference="Inside",
                           kfactor=0.5, reversed_=False, radius=0.0, radii=None):
    points, frame = sketchRollProfile(sketch)
    return RollGeometry(points, thickness, reference, radius, angle, gap, kfactor,
                        frame=frame, startMode="sketch", reversed_=reversed_, radii=radii)


def rollGeometry(type_="Cylinder", thickness=1.0, diameter=100.0, topDiameter=50.0,
                 height=100.0, angle=360.0, gap=0.0, reference="Inside", kfactor=0.5):
    r0 = diameter / 2.0
    r1 = r0 if type_ == "Cylinder" else topDiameter / 2.0
    if height <= eps and abs(r1 - r0) <= eps:
        raise RollException("The height of the roll must be greater than zero")
    return RollGeometry([(r0, 0.0), (r1, height)], thickness, reference, 0.0, angle, gap,
                        kfactor)


def smCreateRoll(type_="Cylinder", thickness=1.0, diameter=100.0, topDiameter=50.0,
                 height=100.0, angle=360.0, gap=0.0, reference="Inside", kfactor=0.5):
    """Create the solid of a rolled cylinder or cone.

    The roll axis is the Z axis and the bottom edge lies at Z = 0.  The
    opening of the roll (seam gap or the part not rolled when the angle
    is less than 360 degrees) is centred on the +X axis.

    The seam gap is measured on the neutral surface at the bottom edge,
    so it is also the gap that is left between the ends of the blank.
    """
    if thickness <= eps:
        raise RollException("The thickness must be greater than zero")
    if type_ == "Cylinder" or abs(diameter - topDiameter) > eps:
        _profileLines(type_, diameter, topDiameter, height, thickness, reference)
    return rollGeometry(type_, thickness, diameter, topDiameter, height, angle, gap,
                        reference, kfactor).solid()


def rollBlankSize(type_="Cylinder", thickness=1.0, diameter=100.0, topDiameter=50.0,
                  height=100.0, angle=360.0, gap=0.0, reference="Inside", kfactor=0.5):
    """Return the analytic size of the flat blank.

    Cylinder: (length, width) of the rectangle.
    Cone: (outer radius, inner radius, sector angle in degrees).
    """
    inner, outer = _profileLines(type_, diameter, topDiameter, height, thickness, reference)
    n0 = inner[0][0] + kfactor * (outer[0][0] - inner[0][0])
    n1 = inner[1][0] + kfactor * (outer[1][0] - inner[1][0])
    width = math.hypot(inner[1][0] - inner[0][0], inner[1][1] - inner[0][1])
    sweep = math.radians(min(angle, 360.0)) - (gap / n0 if gap > 0.0 else 0.0)
    if type_ == "Cylinder" or abs(n1 - n0) < eps:
        return n0 * sweep, width
    sin_a = abs(n1 - n0) / width
    return max(n0, n1) / sin_a, min(n0, n1) / sin_a, math.degrees(sweep * sin_a)


###################################################################################################
# Flat pattern of cylindrical and conical faces
###################################################################################################

def isRollFace(face):
    return isinstance(face.Surface, (Part.Cylinder, Part.Cone))


def _surfaceData(surface):
    """Return (location, axis, radius at v = 0, sin, cos of semi angle).

    For both OCC cylinders and cones a surface point is
    P(u, v) = L + (R + v sin a) (cos u X + sin u Y) + v cos a Z.
    """
    if isinstance(surface, Part.Cone):
        a = surface.SemiAngle
        return surface.Center, surface.Axis, surface.Radius, math.sin(a), math.cos(a)
    return surface.Center, surface.Axis, surface.Radius, 0.0, 1.0


def _isSameRollSurface(s1, s2):
    """Coaxial surfaces of the same kind with parallel generators."""
    if type(s1) is not type(s2):
        return False
    l1, a1, _r1, sin1, _c1 = _surfaceData(s1)
    l2, a2, _r2, sin2, _c2 = _surfaceData(s2)
    if abs(abs(a1.dot(a2)) - 1.0) > 1e-6:
        return False
    if (l2 - l1).cross(a1).Length > 1e-5:
        return False
    # The generator slope seen from the same axis direction.
    sign = 1.0 if a1.dot(a2) > 0 else -1.0
    return abs(sin1 - sign * sin2) < 1e-6


def _generatorOffset(s1, s2):
    """Distance between the generator lines of two coaxial surfaces."""
    l1, a1, r1, sin1, cos1 = _surfaceData(s1)
    l2, a2, r2, _sin2, _cos2 = _surfaceData(s2)
    # Point of s2's generator at v = 0, in s1's (r, z) half plane.
    z2 = (l2 - l1).dot(a1)
    # Normal of s1's generator in the (r, z) plane is (cos, -sin).
    return abs((r2 - r1) * cos1 - z2 * sin1)


def rollThickness(shape, face):
    """Find the sheet thickness from the face opposite to ``face``."""
    best = None
    for other in shape.Faces:
        if other.isSame(face) or not isRollFace(other):
            continue
        if not _isSameRollSurface(face.Surface, other.Surface):
            continue
        t = _generatorOffset(face.Surface, other.Surface)
        if t > eps and (best is None or t < best):
            best = t
    if best is None:
        raise RollException("Could not find the opposite face of the rolled sheet")
    # The square cut edges of a rolled cone are also conical faces.  They
    # are thinner along their generator than the gap to their opposite.
    _umin, _umax, vmin, vmax = face.ParameterRange
    if vmax - vmin < best:
        raise RollException("Select the inside or outside face of the rolled sheet")
    return best


class _RollMapping:
    """Maps (u, v) of a cylindrical or conical face to the flat pattern."""

    def __init__(self, face, thickness, kfactor):
        self.face = face
        self.loc, self.axis, self.radius, self.sin, self.cos = _surfaceData(face.Surface)
        self.isCone = abs(self.sin) > eps
        umin, umax, vmin, vmax = face.ParameterRange
        um, vm = (umin + umax) / 2.0, (vmin + vmax) / 2.0
        # Is this the inside or the outside of the sheet?  The face
        # normal points away from the material.
        radial = face.Surface.value(um, vm) - self.loc
        radial = radial - self.axis * radial.dot(self.axis)
        self.isInside = face.normalAt(um, vm).dot(radial) < 0.0
        # Offset from this face to the neutral surface, along the
        # outward normal of the generator.
        self.delta = kfactor * thickness if self.isInside else -(1.0 - kfactor) * thickness
        self.thickness = thickness
        self.kfactor = kfactor
        # Radius of the neutral surface at v = 0.
        self.neutralRadius0 = self.radius + self.delta * self.cos
        if self.neutralRadius0 <= eps:
            raise RollException("The neutral radius of the roll must be greater than zero")
        self.umid, self.vmid = um, vm

    def neutralRadius(self, v):
        return self.neutralRadius0 + v * self.sin

    def map(self, u, v):
        """Flat coordinates of the surface point (u, v)."""
        u -= self.umid
        if not self.isCone:
            return Vector(self.neutralRadius0 * u, v, 0.0)
        # Slant distance to the apex of the neutral cone, and developed
        # angle.  A negative sine (cone opening downwards) gives a point
        # reflection, which is still a valid development.
        slant = self.neutralRadius(v) / self.sin
        phi = u * self.sin
        return Vector(slant * math.cos(phi), slant * math.sin(phi), 0.0)

    def inverse(self, x, y):
        """Surface parameters (u, v) of the flat point (x, y)."""
        if not self.isCone:
            return (x / self.neutralRadius0 + self.umid, y)
        slant = math.hypot(x, y)
        if self.sin < 0.0:
            slant, phi = -slant, math.atan2(-y, -x)
        else:
            phi = math.atan2(y, x)
        v = (slant * self.sin - self.neutralRadius0) / self.sin
        return (phi / self.sin + self.umid, v)

    def offsetSurface(self, h):
        """Copy of the face surface moved to ``h`` outside the neutral
        surface, with the same (u, v) parameters."""
        d = self.delta + h
        surface = self.face.Surface.copy()
        surface.Radius = self.radius + d * self.cos
        if self.isCone:
            surface.Center = self.loc - self.axis * (d * self.sin)
        return surface

    def placement(self):
        """Placement that brings the flat pattern tangent to the roll.

        The flat sheet touches the neutral surface at the middle of the
        face, with its material on the same side as the rolled sheet.
        """
        return self.placementAt(self.umid, self.vmid)

    def placementAt(self, um, vm):
        """Placement that brings the flat pattern tangent to the roll at
        the surface point (um, vm)."""
        h = 1e-4
        p2 = self.map(um, vm)
        a2 = (self.map(um + h, vm) - self.map(um - h, vm)).normalize()
        b2 = (self.map(um, vm + h) - self.map(um, vm - h)).normalize()
        s = self.face.Surface
        a3 = (s.value(um + h, vm) - s.value(um - h, vm)).normalize()
        b3 = (s.value(um, vm + h) - s.value(um, vm - h)).normalize()
        radial = s.value(um, vm) - self.loc
        radial = (radial - self.axis * radial.dot(self.axis)).normalize()
        # Outward normal of the sheet at that point.
        n_out = radial * self.cos - self.axis * self.sin
        p3 = s.value(um, vm) + n_out * self.delta
        r2 = Rotation(a2, b2, a2.cross(b2), "ZXY")
        r3 = Rotation(a3, b3, a3.cross(b3), "ZXY")
        rot = r3.multiply(r2.inverted())
        return Placement(p3 - rot.multVec(p2), rot), rot.inverted().multVec(n_out)

    def mapEdge(self, edge):
        """Map an edge of the face to the flat pattern."""
        curve, first, last = self.face.curveOnSurface(edge)
        p_first, p_last = curve.value(first), curve.value(last)
        start = self.map(p_first.x, p_first.y)
        end = self.map(p_last.x, p_last.y)
        if start.distanceToPoint(end) < eps and abs(last - first) < eps:
            return None
        is_line = isinstance(curve, (Part.Geom2d.Line2d, Part.Geom2d.Line2dSegment))
        if is_line:
            du, dv = p_last.x - p_first.x, p_last.y - p_first.y
            if not self.isCone or abs(du) < 1e-9:
                # Affine map (cylinder) or a generator line (cone).
                return Part.makeLine(start, end)
            if abs(dv) < 1e-9:
                # Circle of the cone: arc around the apex.
                mid = curve.value((first + last) / 2.0)
                return Part.Arc(start, self.map(mid.x, mid.y), end).toShape()
        points = []
        for i in range(_SAMPLES + 1):
            p = curve.value(first + (last - first) * i / _SAMPLES)
            points.append(self.map(p.x, p.y))
        points[0], points[-1] = start, end
        spline = Part.BSplineCurve()
        spline.interpolate(points)
        return spline.toShape()

    def mapWire(self, wire):
        edges = []
        for edge in wire.OrderedEdges:
            flat = self.mapEdge(edge)
            if flat is not None:
                edges.append(flat)
        return Part.Wire(Part.__sortEdges__(edges))


def unrollFace(face, thickness, kfactor):
    """Develop a cylindrical or conical sheet metal face.

    Returns (flat face in the XY plane, placement to show it tangent to
    the roll, extrusion direction in flat coordinates).  The flat face
    lies on the neutral surface; the sheet goes from ``-K * t`` to
    ``(1 - K) * t`` along the extrusion direction.
    """
    if not isRollFace(face):
        raise RollException("The selected face is not cylindrical or conical")
    mapping = _RollMapping(face, thickness, kfactor)
    outer = mapping.mapWire(face.OuterWire)
    holes = [mapping.mapWire(w) for w in face.Wires if not w.isSame(face.OuterWire)]
    flat = Part.makeFace([outer] + holes, "Part::FaceMakerBullseye")
    placement, direction = mapping.placement()
    return flat, placement, direction


def _unrollSolid(face, thickness, kfactor):
    flat, placement, direction = unrollFace(face, thickness, kfactor)
    solid = flat.translated(direction * (-kfactor * thickness)).extrude(direction * thickness)
    # Move the geometry itself: a feature drops the placement of the
    # shape it is given.
    solid.transformShape(placement.toMatrix(), True)
    bb = flat.BoundBox
    return solid, flat.translated(Vector(-bb.XMin, -bb.YMin, 0.0))


def findObjectOfClass(obj, className):
    """The first object of ``obj``'s history whose proxy is ``className``."""
    seen = set()
    stack = [obj]
    while stack:
        item = stack.pop()
        if isinstance(item, (tuple, list)):
            item = item[0] if item else None
        if item is None or not hasattr(item, "Name") or item.Name in seen:
            continue
        seen.add(item.Name)
        if type(getattr(item, "Proxy", None)).__name__ == className:
            return item
        for attr in ("BaseFeature", "Base", "baseObject", "Flat"):
            value = getattr(item, attr, None)
            if value is not None:
                stack.append(value)
    return None


def _proxyName(obj):
    return type(getattr(obj, "Proxy", None)).__name__


def latestFoldedFeature(body):
    """Last feature of ``body`` that holds the folded part.

    Features between an Unfold feature and its Refold hold the flat, so
    while the tip is one of them, the folded part is the feature before
    the Unfold feature.
    """
    feature = body.Tip
    while feature is not None:
        node, flatFrom = feature, None
        while node is not None:
            name = _proxyName(node)
            if name == "SMRefoldFeature":
                break
            if name == "SMUnfoldFeature":
                flatFrom = node
                break
            node = getattr(node, "BaseFeature", None)
        if flatFrom is None:
            return feature
        feature = flatFrom.BaseFeature
    return None


def openUnfoldFeature(feature):
    """The Unfold feature whose flat ``feature`` is part of (an Unfold
    feature in its history that was not refolded yet), or None."""
    while feature is not None:
        name = _proxyName(feature)
        if name == "SMUnfoldFeature":
            return feature
        if name == "SMRefoldFeature":
            # Skip the flat this Refold closes.
            unfold = getattr(feature, "UnfoldFeature", None)
            feature = unfold.BaseFeature if unfold is not None else None
            continue
        feature = getattr(feature, "BaseFeature", None)
    return None


def _isAncestor(ancestor, feature):
    while feature is not None:
        if feature is ancestor:
            return True
        feature = getattr(feature, "BaseFeature", None)
    return False


def matchFace(face, shape):
    """Name of the face of ``shape`` that continues ``face`` (same plane,
    or same cylinder or cone, sharing the most area with it)."""
    planar = face.Surface.TypeId == "Part::GeomPlane"
    if not planar and not isRollFace(face):
        return None
    if planar:
        normal = face.normalAt(0, 0)
        point = face.Vertexes[0].Point
    best, bestArea = None, 1e-9
    for i, other in enumerate(shape.Faces):
        if planar:
            if other.Surface.TypeId != "Part::GeomPlane":
                continue
            if other.normalAt(0, 0).dot(normal) < 1.0 - 1e-7:
                continue
            if abs((other.Vertexes[0].Point - point).dot(normal)) > 1e-6:
                continue
        elif not isRollFace(other) or not _isSameRollSurface(face.Surface, other.Surface):
            continue
        try:
            area = face.common(other).Area
        except Part.OCCError:
            continue
        if area > bestArea:
            best, bestArea = f"Face{i + 1}", area
    return best


def unfoldBase(unfold, allowFlat=False):
    """Object and face an Unfold works on.

    The Unfold links the face of the feature that was selected.  With
    FollowBody set, features added to the Body after it are followed:
    the face is looked for again in the last feature of the Body that
    holds the folded part.  While the tip of the Body is a flat that was
    worked on after an Unfold feature, the flat is refolded the way a
    Refold feature would do it, so the changes made on the flat show too.

    With ``allowFlat``, when that flat is still flat and was unfolded the
    same way, a _FlatAtTip is returned instead: the folded feature and
    the flat itself, which is much faster than refolding it.
    """
    baseObj, baseFace = SheetMetalTools.smGetSubElementName(unfold.baseObject[1][0])
    if baseObj is None:
        return unfold.baseObject[0], baseFace
    if not getattr(unfold, "FollowBody", False):
        return baseObj, baseFace
    body = SheetMetalTools.smGetParentBody(baseObj)
    if body is None or body.TypeId != "PartDesign::Body":
        return baseObj, baseFace
    latest = latestFoldedFeature(body)
    if latest is None or not _isAncestor(baseObj, latest):
        return baseObj, baseFace
    name = baseFace
    if latest is not baseObj:
        name = matchFace(baseObj.Shape.getElement(baseFace), latest.Shape)
        if name is None:
            FreeCAD.Console.PrintWarning(
                f"{unfold.Label}: the unfolded face of {baseObj.Label} is no longer in "
                f"{latest.Label}, unfolding {baseObj.Label}\n")
            return baseObj, baseFace
    tip = body.Tip
    unfoldFeature = openUnfoldFeature(tip)
    if (unfoldFeature is None or tip is unfoldFeature
            or unfoldFeature.BaseFeature is not latest):
        return latest, name
    if allowFlat and _sameFlat(unfold, unfoldFeature, latest, name, tip):
        return _FlatAtTip(latest, name, tip), name
    try:
        refolded = _RefoldedFlat(unfoldFeature, tip)
    except Exception as e:  # noqa: BLE001 (any modelling failure)
        FreeCAD.Console.PrintWarning(
            f"{unfold.Label}: the flat {tip.Label} could not be refolded ({e}), "
            f"unfolding {latest.Label}\n")
        return latest, name
    refoldedName = matchFace(latest.Shape.getElement(name), refolded.Shape)
    if refoldedName is None:
        return latest, name
    return refolded, refoldedName


def _sameFlat(unfold, unfoldFeature, latest, name, tip):
    """True when ``tip`` is a flat sheet lying where the Unfold object
    puts the flat of ``latest`` (same face and settings)."""
    if unfoldFeature.FaceName != name or isRollPart(latest, latest.Shape, name):
        return False
    if any(getattr(unfold, p, None) != getattr(unfoldFeature, p, None)
           for p in unfold_feature_settings):
        return False
    face = latest.Shape.getElement(name)
    if face.Surface.TypeId != "Part::GeomPlane":
        return False
    normal = face.Surface.Axis
    flat, edited = unfoldFeature.Shape, tip.Shape
    if len(edited.Solids) != 1:
        return False
    levels = [v.Point.dot(normal) for v in flat.Vertexes]
    lo, hi = min(levels) - 1e-6, max(levels) + 1e-6
    return all(lo <= v.Point.dot(normal) <= hi for v in edited.Vertexes)


class _FlatAtTip:
    """The folded feature an Unfold object unfolds and the edited flat
    at the tip of the Body, which replaces the unfolded shape."""

    def __init__(self, base, baseFace, tip):
        self.Base, self.BaseFace = base, baseFace
        self.Flat = tip.Shape.transformed(base.Placement.toMatrix().inverse())
        self.Label = tip.Label


class _RefoldedFlat:
    """Stand-in for a document object: the folded part a Refold feature
    at the tip of a Body would make of the flat there."""

    TypeId = "Part::Feature"

    def __init__(self, unfoldFeature, tip):
        self.Name = tip.Name + "_Refolded"
        self.Label = tip.Label
        self.Document = tip.Document
        # History of the folded part, for isRolledSheet() and the roll.
        self.BaseFeature = unfoldFeature.BaseFeature
        self.Shape = refoldBodyFlat(unfoldFeature, _bodyShape(tip))
        self.Placement = self.Shape.Placement


def restoreSplitEdges(result, original, tol=1e-6):
    """Split the faces of a refolded ``result`` along the edges of the
    folded ``original`` they lost.

    Fusing the refolded pieces merges faces that lie in one plane, such
    as the sides of a flange, its bend and the base.  Sheet metal tools
    (Make Wall with the material inside, reliefs...) work on single
    faces, so the faces are split again as in the original part.
    """
    if len(result.Solids) != 1:
        return result
    known = [(e.CenterOfMass, e.Length) for e in result.Edges]
    boundary = result.Edges
    missing = []
    for edge in original.Edges:
        mid, length = edge.CenterOfMass, edge.Length
        if any((m - mid).Length < tol and abs(l - length) < tol for m, l in known):
            continue
        # The whole edge must lie on a face of the result, from boundary
        # to boundary, so that it splits the face in two.
        ends = [Part.Vertex(v.Point) for v in edge.Vertexes]
        if len(ends) != 2 or result.distToShape(Part.Vertex(mid))[0] > tol:
            continue
        if not all(min(b.distToShape(v)[0] for b in boundary) < tol for v in ends):
            continue
        missing.append(edge)
    if not missing:
        return result
    try:
        pieces, _map = result.generalFuse(missing, tol)
    except Part.OCCError:
        return result
    solids = pieces.Solids
    if len(solids) != 1 or not solids[0].isValid() \
            or abs(solids[0].Volume - result.Volume) > 1e-6 * max(result.Volume, 1.0):
        return result
    return solids[0]


def forwardSolids(shape):
    """``shape`` with its solids in forward orientation.

    Booleans of a solid whose orientation is reversed (material outside
    its faces) keep the wrong side: tools applied after a Refold, such as
    Make Bend, would remove nearly all of the part.
    """
    solids = shape.Solids
    if not any(s.Orientation == "Reversed" for s in solids):
        return shape
    fixed = []
    for solid in solids:
        if solid.Orientation == "Reversed":
            shells = []
            for shell in solid.Shells:
                shell = Part.Shell(shell.Faces)
                shells.append(shell)
            rebuilt = Part.Solid(shells[0])
            if rebuilt.Volume < 0:
                shells[0].reverse()
                rebuilt = Part.Solid(shells[0])
            if len(shells) > 1 or not rebuilt.isValid():
                rebuilt = solid  # Keep it as it is (voids are not rebuilt).
            solid = rebuilt
        fixed.append(solid)
    return fixed[0] if len(fixed) == 1 else Part.makeCompound(fixed)


def refoldBodyFlat(unfoldFeature, flat):
    """Fold ``flat`` back the way ``unfoldFeature`` unfolded its base."""
    bent = _bodyShape(unfoldFeature.BaseFeature)
    faceName = unfoldFeature.FaceName
    if isRollPart(unfoldFeature.BaseFeature, bent, faceName):
        return refoldPart(unfoldFeature.BaseFeature, flat, bent, faceName,
                          _kfactorFunction(unfoldFeature))
    import SheetMetalRefold

    bac = SheetMetalRefold.bendAllowance(unfoldFeature, bent, faceName)
    return SheetMetalRefold.refold(flat, bent, faceName, bac)


def unrollSetup(shape, faceName, kfactorFunc):
    """Thickness, K-factor and flat mapping of a rolled sheet face."""
    face = shape.getElement(faceName)
    if not isRollFace(face):
        raise RollException("Select the inside or outside face of a cylindrical or "
                            "conical part of the rolled sheet")
    thickness = rollThickness(shape, face)
    _loc, _axis, radius, sin_a, cos_a = _surfaceData(face.Surface)
    _umin, _umax, vmin, vmax = face.ParameterRange
    probe = _RollMapping(face, thickness, 0.0)
    # Smallest inside radius of the sheet, used for the K-factor lookup.
    radii = [radius + v * sin_a for v in (vmin, vmax)]
    inside = min(radii) + (0.0 if probe.isInside else -thickness * cos_a)
    kfactor = kfactorFunc(inside, thickness)
    mapping = _RollMapping(face, thickness, kfactor)
    return face, thickness, kfactor, mapping


def unrollShape(shape, faceName, kfactorFunc):
    """Flat pattern of a rolled sheet metal shape.

    ``kfactorFunc(insideRadius, thickness)`` returns the ANSI K-factor.
    Returns (flat solid placed tangent to the roll, flat face at the
    origin for the sketch, thickness).
    """
    face, thickness, kfactor, _mapping = unrollSetup(shape, faceName, kfactorFunc)
    solid, sketchFace = _unrollSolid(face, thickness, kfactor)
    return solid, sketchFace, thickness


def _pcurve(points):
    """2D line or interpolated curve through (u, v) points."""
    from FreeCAD import Base

    p0, p1 = points[0], points[-1]
    chord = (p1[0] - p0[0], p1[1] - p0[1])
    clen = math.hypot(*chord)
    straight = clen > 1e-12 and all(
        abs((p[0] - p0[0]) * chord[1] - (p[1] - p0[1]) * chord[0]) / clen < 1e-9
        for p in points)
    if straight:
        return Part.Geom2d.Line2dSegment(Base.Vector2d(*p0), Base.Vector2d(*p1))
    curve = Part.Geom2d.BSplineCurve2d()
    curve.interpolate([Base.Vector2d(*p) for p in points])
    return curve


def _cylinderArcPcurve(edge, mapping):
    """Exact (u, v) curve of a flat circle or arc on a cylinder.

    The flat to (u, v) map of a cylinder only scales x, so circles
    become ellipses with axes along u and v.
    """
    from FreeCAD import Base

    curve = edge.Curve
    if curve.TypeId != "Part::GeomCircle" or abs(abs(curve.Axis.z) - 1.0) > 1e-9:
        return None
    c, rho, rn = curve.Center, curve.Radius, mapping.neutralRadius0
    ru, rv = rho / rn, rho * abs(getattr(mapping, "vScale", 1.0))
    cu, cv = mapping.inverse(c.x, c.y)
    centre = Base.Vector2d(cu, cv)
    if ru <= rv:
        # Major axis along v, turning counterclockwise.
        ellipse = Part.Geom2d.Ellipse2d(Base.Vector2d(cu, cv + rv),
                                        Base.Vector2d(cu - ru, cv), centre)
    else:
        ellipse = Part.Geom2d.Ellipse2d(Base.Vector2d(cu + ru, cv),
                                        Base.Vector2d(cu, cv + rv), centre)
    first, last = edge.ParameterRange
    if edge.isClosed():
        return ellipse
    pts = [edge.valueAt(t) for t in (first, (first + last) / 2.0, last)]
    params = [ellipse.parameter(Base.Vector2d(*mapping.inverse(p.x, p.y))) for p in pts]
    t0, tm, t1 = params
    twopi = 2.0 * math.pi
    if (tm - t0) % twopi < (t1 - t0) % twopi:
        a, b = t0, t0 + (t1 - t0) % twopi
    else:
        a, b = t1, t1 + (t0 - t1) % twopi
    arc = Part.Geom2d.ArcOfEllipse2d(ellipse, a, b)
    return arc


def refoldShape(flatShape, rollShape, faceName, kfactorFunc):
    """Roll a (possibly edited) flat pattern back onto its rolled sheet.

    ``flatShape`` is the flat solid as Unfold placed it, for example
    with holes or cutouts made on it.  Its outline at the neutral plane
    is wrapped onto the neutral surface of the roll face ``faceName`` of
    ``rollShape``, and the sheet is rebuilt with square edges.
    """
    face, thickness, kfactor, mapping = unrollSetup(rollShape, faceName, kfactorFunc)
    placement, direction = mapping.placement()
    toLocal = placement.inverse().toMatrix()
    local = flatShape.transformed(toLocal)
    # The flat of the roll as it is now: material of the edited flat
    # inside it is rolled, material outside it (walls, hems, tabs made
    # on the flat) follows the edge of the sheet it is attached to.
    # Material added in the plane of the sheet is rolled with it.
    region, _face, _t = unrollShape(rollShape, faceName, kfactorFunc)
    region = region.transformed(toLocal)
    zmin, zmax = region.BoundBox.ZMin - 1e-6, region.BoundBox.ZMax + 1e-6
    extra = []
    if local.Solids:
        extra = [solid for solid in local.cut(region).Solids if solid.Volume > 1e-6
                 and (solid.BoundBox.ZMin < zmin or solid.BoundBox.ZMax > zmax)]
    sheet = local.cut(Part.makeCompound(extra)) if extra else local
    wires = sheet.slice(direction, 0.0)
    if not wires:
        raise RollException("The flat shape does not lie on the unfolded sheet")
    plane = Part.makeFace(wires, "Part::FaceMakerBullseye")
    pieces = [wrapFlatFace(f, mapping, -kfactor * thickness, (1.0 - kfactor) * thickness)
              for f in plane.Faces]
    for solid in extra:
        _d, pairs, _info = solid.distToShape(region)
        q = pairs[0][1]
        u, v = mapping.inverse(q.x, q.y)
        # Only material along a straight generator of the roll (the
        # seam edges) can stay attached all along.
        contact = [mapping.inverse(p.x, p.y)[0] for p in
                   (vx.Point for vx in solid.Vertexes)
                   if region.distToShape(Part.Vertex(p))[0] < 1e-6]
        if contact and max(contact) - min(contact) > 1e-6:
            FreeCAD.Console.PrintWarning(
                "Refold: material added along a curved edge of a rolled sheet "
                "can not be rolled with it; it is kept flat\n")
        attach, _n = mapping.placementAt(u, v)
        pieces.append(solid.transformed(attach.toMatrix()))
    if len(pieces) == 1:
        return pieces[0]
    result = pieces[0].fuse(pieces[1:], 1e-6).removeSplitter()
    return result.Solids[0] if len(result.Solids) == 1 else result


def _wallFace(e0, e1):
    """Face between two matching edges of the inner and outer surfaces:
    planar when they lie in one plane (so it merges with the walls of
    the flat parts next to it), ruled otherwise."""
    if not e0.isClosed() and not e1.isClosed():
        try:
            p0, q0 = e0.Vertexes[0].Point, e0.Vertexes[-1].Point
            p1, q1 = e1.Vertexes[0].Point, e1.Vertexes[-1].Point
            if p0.distanceToPoint(e0.valueAt(e0.FirstParameter)) > 1e-7:
                p0, q0 = q0, p0
            if p1.distanceToPoint(e1.valueAt(e1.FirstParameter)) > 1e-7:
                p1, q1 = q1, p1
            wire = Part.Wire([e0, Part.makeLine(q0, q1), e1, Part.makeLine(p1, p0)])
            if wire.isClosed() and wire.findPlane(1e-7) is not None:
                face = Part.Face(wire)
                if face.isValid() and face.Area > 0.0:
                    return face
        except Part.OCCError:
            pass
    return Part.makeRuledSurface(e0, e1)


def _planarFace(face):
    """``face`` (a flat ring made as a surface of revolution) on a plane."""
    try:
        normal = face.normalAt(*face.Surface.parameter(face.Vertexes[0].Point))
        planar = Part.Face(Part.Plane(face.Vertexes[0].Point, normal), face.OuterWire)
        holes = [w for w in face.Wires if not w.isSame(face.OuterWire)]
        if holes:
            planar.cutHoles(holes)
        planar.validate()
        if (planar.Surface.TypeId == "Part::GeomPlane" and planar.isValid()
                and abs(planar.Area - face.Area) <= 1e-6 * max(1.0, face.Area)):
            return planar
    except Part.OCCError:
        pass
    return face


def wrapFlatFace(plane, mapping, inner, outer):
    """Wrap a flat face of the neutral plane onto a curved sheet.

    ``plane`` lies in a plane parallel to XY.  ``mapping.inverse(x, y)``
    gives the surface parameters of a flat point and
    ``mapping.offsetSurface(h)`` the surface at ``h`` outside the
    neutral surface.  The sheet goes from ``inner`` to ``outer`` and its
    edges are square to the neutral surface.
    """
    from FreeCAD import Base

    outer_wire = plane.OuterWire
    holes = [w for w in plane.Wires if not w.isSame(outer_wire)]

    def surfaceAt(h):
        analytic = getattr(mapping, "analyticSurface", None)
        analytic = analytic(h) if analytic is not None else None
        if analytic is None:
            return mapping.offsetSurface(h), None
        return analytic[0], analytic[1:]
    surfaces = [surfaceAt(inner), surfaceAt(outer)]

    def onSurface(curve, surface):
        surface, change = surface
        if change is not None:
            a, sign = change
            curve = curve.copy()
            if sign < 0.0:
                curve.mirror(Base.Vector2d(0, 0), Base.Vector2d(1, 0))
            if a:
                curve.translate(Base.Vector2d(0, a))
        return curve.toShape(surface, curve.FirstParameter, curve.LastParameter)

    def wirePcurves(wire):
        curves = []
        for edge in wire.OrderedEdges:
            exact = None if mapping.isCone else _cylinderArcPcurve(edge, mapping)
            if exact is not None:
                curves.append(exact)
                continue
            isLine = edge.Curve.TypeId == "Part::GeomLine"
            n = 2 if isLine and not mapping.isCone else _SAMPLES
            first, last = edge.ParameterRange
            if edge.Orientation == "Reversed":
                first, last = last, first
            pts = [edge.valueAt(first + (last - first) * i / n) for i in range(n + 1)]
            uv = [mapping.inverse(p.x, p.y) for p in pts]
            curves.append(_pcurve(uv))
        return curves

    loops = [wirePcurves(outer_wire)] + [wirePcurves(h) for h in holes]

    def faceOn(surface, h):
        wiresOn = [Part.Wire([onSurface(c, surface) for c in loop]) for loop in loops]
        f = Part.Face(surface[0], wiresOn[0])
        if len(wiresOn) > 1:
            f.cutHoles(wiresOn[1:])
        f.validate()
        if getattr(mapping, "isPlanar", lambda _h: False)(h):
            f = _planarFace(f)
        return f

    faces = [faceOn(surf, h) for surf, h in zip(surfaces, (inner, outer))]
    for loop in loops:
        for c in loop:
            e0 = onSurface(c, surfaces[0])
            e1 = onSurface(c, surfaces[1])
            faces.append(_wallFace(e0, e1))
    shell = Part.Shell(faces)
    shell.sewShape()
    # Orient all faces the same way (the walls come from loops that run
    # either way round).
    shell.fix(1e-7, 1e-7, 1e-7)
    solid = Part.Solid(shell)
    solid.fix(1e-7, 1e-7, 1e-7)
    if solid.Volume < 0.0:
        solid.complement()
    return solid


def flatPatternEdges(face, tolerance=0.01):
    """Edges of a flat face as lines and arcs only, for sketches."""
    from SheetMetalNewUnfolder import Edge2DCleanup

    return Edge2DCleanup.eliminate_bsplines(face.Edges, tolerance)


###################################################################################################
# Development of rolled sheets with bends (strip)
###################################################################################################

unroll_references = ["Selected face", "Neutral centroid"]


class _BandMapping:
    """Maps the flat strip of one band of a rolled profile onto the band.

    The band is a straight part (cylinder, cone or flat ring) or a bend
    (torus) of the profile, revolved around the roll axis.  Flat x goes
    around the axis (the whole strip length covers the rolled angle) and
    flat y along the profile.
    """

    isCone = False

    def __init__(self, strip, band):
        self.strip = strip
        self.band = band
        # Scale of v per flat unit, used for exact pcurves of circles.
        self.vScale = 1.0 if band["kind"] == "L" else 1.0 / band["rho"]

    @property
    def neutralRadius0(self):
        # Flat length per unit of u, used for exact pcurves of circles.
        return self.strip.refRadius

    def inverse(self, x, y):
        s, b = self.strip, self.band
        u = s.phi0 + s.uSign * s.xdir * x / s.refRadius
        if b["kind"] == "L":
            return (u, y - b["y0"])
        return (u, b["a0"] + (y - b["y0"]) / b["rho"])

    def curve(self, h):
        b = self.band
        if b["kind"] == "L":
            n = Vector(b["n"][0], 0.0, b["n"][1])
            return Part.Line(b["p0"] + n * h, b["p1"] + n * h)
        return Part.Circle(b["c"], b["axis"], b["rho"] + h)

    def offsetSurface(self, h):
        return Part.SurfaceOfRevolution(self.curve(h), Vector(), Vector(0, 0, 1))

    def analyticSurface(self, h):
        """The surface at ``h`` as a cylinder, cone or torus, so FreeCAD
        tools (Measure, Make Wall...) see the radius of the faces.

        Returns (surface, a, s): its parameters are (u, a + s * v) of
        offsetSurface's (u, v), with s = +1 or -1.  None for a flat ring
        or a degenerate torus."""
        b = self.band
        if b["kind"] == "L":
            line = self.curve(h)
            p, d = line.Location, line.Direction
            if abs(d.z) < 1e-12:
                return None
            sign = 1.0 if d.z > 0.0 else -1.0
            if abs(d.x) < 1e-12:
                surface = Part.Cylinder()
                surface.Radius = p.x
                return surface, p.z, sign
            surface = Part.Cone()
            surface.Center = Vector(0, 0, p.z)
            surface.Radius = p.x
            surface.SemiAngle = math.atan2(sign * d.x, sign * d.z)
            return surface, 0.0, sign
        circle = self.curve(h)
        c, minor = circle.Center, circle.Radius
        if c.x <= minor + 1e-9:
            return None
        surface = Part.Toroid()
        surface.Center = Vector(0, 0, c.z)
        surface.MajorRadius = c.x
        surface.MinorRadius = minor

        def angle(t):
            q = circle.value(t) - c
            return math.atan2(q.z, q.x)
        a = angle(0.0)
        quarter = (angle(math.pi / 2.0) - a) % (2.0 * math.pi)
        return surface, a, 1.0 if quarter < math.pi else -1.0

    def isPlanar(self, h):
        b = self.band
        return b["kind"] == "L" and abs(self.curve(h).Direction.z) < 1e-12

    def point(self, x, y):
        u, v = self.inverse(x, y)
        return self.offsetSurface(0.0).value(u, v)


class RollStrip:
    """Flat strip of a rolled sheet whose profile has several parts.

    The strip is as wide as the developed profile: its straight parts
    and, for every bend, the bend allowance.  Its length is the rolled
    angle at the neutral radius of the reference band (the selected
    face) or of the centroid of the profile.  Parts at other radii are
    stretched or shrunk when they are rolled, as in the real process.
    """

    def __init__(self, geo, kfactorFunc, reference="Selected face", face=None):
        t = geo.thickness
        self.geo, self.thickness = geo, t
        self.bands = []
        y = 0.0
        for i in range(len(geo.dirs)):
            if i > 0:
                bend = geo.bends[i - 1]
                if bend is not None:
                    y = self._addBend(bend, y, kfactorFunc)
            d, n = geo.dirs[i], geo.normals[i]
            t0, t1 = geo.trims[i]
            p = geo.points[i]
            length = _len2(_vec2(p, geo.points[i + 1])) - t0 - t1
            if length <= eps:
                continue
            a = _add2(_add2(p, n, geo.innerOffset), d, t0)
            b = _add2(a, d, length)
            k = kfactorFunc(max(min(a[0], b[0]), eps), t)
            p0 = _add2(a, n, k * t)
            p1 = _add2(b, n, k * t)
            self.bands.append({"kind": "L", "y0": y, "y1": y + length, "k": k, "n": n, "d": d,
                               "p0": Vector(p0[0], 0.0, p0[1]),
                               "p1": Vector(p1[0], 0.0, p1[1])})
            y += length
        self.width = y
        self.phiMid = math.radians(geo.sweep) / 2.0
        # Orientation of the angle parameter of the revolved surfaces.
        probe = Part.SurfaceOfRevolution(Part.Line(Vector(1, 0, 0), Vector(1, 0, 1)),
                                         Vector(), Vector(0, 0, 1))
        self.uSign = 1.0 if probe.value(0.5, 0.0).y > 0.0 else -1.0
        # Unfolding from a seam face unrolls the strip from that seam;
        # otherwise it is tangent to the roll at the middle.
        self.place = self._seamSide(face) if face is not None else None
        if self.place is None:
            self.place = "middle"
        sweep = math.radians(geo.sweep)
        self.phi0, self.xdir = {"middle": (self.phiMid, 1.0), "start": (0.0, 1.0),
                                "end": (sweep, -1.0)}[self.place]
        index = self._bandOfFace(face) if face is not None else None
        if (reference == "Selected face" and index is not None
                and self.bands[index]["kind"] == "L"):
            self.refBand = index
        else:
            self.refBand = None
        self.refRadius = self._neutralRadius(self.refBand)
        if self.refRadius <= eps:
            raise RollException("The neutral radius of the roll must be greater than zero")
        self.length = math.radians(geo.sweep) * self.refRadius
        self.x0 = -self.length / 2.0 if self.place == "middle" else 0.0
        self._frame()

    def _addBend(self, bend, y, kfactorFunc):
        geo, t = self.geo, self.thickness
        i = bend["index"]
        radius = bend["radius"]
        k = kfactorFunc(radius, t) if radius > eps else kfactorFunc(eps, t)
        rho = radius + k * t
        sgn = 1.0 if bend["concaveInside"] else -1.0
        c2 = bend["centre"]
        c = Vector(c2[0], 0.0, c2[1])
        us = Vector(geo.normals[i - 1][0] * sgn, 0.0, geo.normals[i - 1][1] * sgn)
        ue = Vector(geo.normals[i][0] * sgn, 0.0, geo.normals[i][1] * sgn)
        width = bend["angle"] * rho
        for axis in (Vector(0, 1, 0), Vector(0, -1, 0)):
            circle = Part.Circle(c, axis, rho)
            a0 = circle.parameter(c + us * rho)
            a1 = circle.parameter(c + ue * rho)
            if (a1 - a0) % (2.0 * math.pi) <= math.pi + 1e-9:
                break
        # Inner and outer surfaces of the bend, measured from its neutral
        # surface away from the centre.
        self.bands.append({"kind": "A", "y0": y, "y1": y + width, "k": k, "rho": rho,
                           "c": c, "axis": axis, "a0": a0, "radius": radius,
                           "angle": bend["angle"], "concave": bend["concaveInside"]})
        return y + width

    def _neutralRadius(self, index):
        """Neutral radius (distance to the axis) of a band at its middle,
        or of the centroid of the strip."""
        if index is not None:
            b = self.bands[index]
            return _BandMapping(self, b).curve(0.0).value(
                (b["y1"] - b["y0"]) / 2.0 if b["kind"] == "L"
                else b["a0"] + (b["y1"] - b["y0"]) / 2.0 / b["rho"]).x
        total = moment = 0.0
        for b in self.bands:
            curve = _BandMapping(self, b).curve(0.0)
            steps = 16
            for s in range(steps):
                y = (b["y1"] - b["y0"]) * (s + 0.5) / steps
                v = y if b["kind"] == "L" else b["a0"] + y / b["rho"]
                w = (b["y1"] - b["y0"]) / steps
                total += w
                moment += w * curve.value(v).x
        return moment / total

    def _bandOfFace(self, face):
        """Index of the band a face of the rolled shape lies on."""
        local = face.transformed(self.geo.localToShape().inverse())
        umin, umax, vmin, vmax = local.ParameterRange
        p = local.valueAt((umin + umax) / 2.0, (vmin + vmax) / 2.0)
        r, z = math.hypot(p.x, p.y), p.z
        q = Vector(r, 0.0, z)
        if local.Surface.TypeId == "Part::GeomPlane":
            return None
        best, bestDist = None, 1e9
        for i, b in enumerate(self.bands):
            curve = _BandMapping(self, b).curve(0.0)
            v = curve.parameter(q)
            if b["kind"] == "L":
                v = max(0.0, min(b["y1"] - b["y0"], v))
            dist = curve.value(v).distanceToPoint(q)
            if dist < bestDist:
                best, bestDist = i, dist
        return best

    def mapping(self, band):
        return _BandMapping(self, band)

    def bandAt(self, y):
        for b in self.bands:
            if y <= b["y1"] + 1e-9:
                return b
        return self.bands[-1]

    def _seamSide(self, face):
        """"start" or "end" when ``face`` is a seam face of the roll
        (a planar end of the rolled angle), else None."""
        geo = self.geo
        if geo.closed or face.Surface.TypeId != "Part::GeomPlane":
            return None
        local = face.transformed(geo.localToShape().inverse())
        normal = local.Surface.Axis
        if abs(normal.z) > 1e-6:
            return None
        if any(abs(v.Point.x * normal.x + v.Point.y * normal.y) > 1e-5
               for v in local.Vertexes):
            return None
        c = local.CenterOfMass
        phi = math.degrees(math.atan2(c.y, c.x)) % 360.0
        for side, target in (("start", 0.0), ("end", geo.sweep % 360.0)):
            if min(abs(phi - target), 360.0 - abs(phi - target)) < 1e-4:
                return side
        return None

    def _frame(self):
        """Matrix from strip coordinates to roll coordinates.

        In the middle placement the strip is tangent to the reference
        band (or the widest straight band) at the middle of the rolled
        angle.  From a seam, it starts at the seam and goes away from
        the roll, in the plane tangent to that band at the seam.
        """
        if self.refBand is not None:
            band = self.bands[self.refBand]
        else:
            straight = [b for b in self.bands if b["kind"] == "L"]
            band = max(straight, key=lambda b: b["y1"] - b["y0"])
        self.baseBand = band
        y = (band["y0"] + band["y1"]) / 2.0
        m = self.mapping(band)
        h = 1e-4
        p = m.point(0.0, y)
        ex = (m.point(h, y) - m.point(-h, y)).normalize()
        if self.place != "middle":
            ex = -ex
        ey = (m.point(0.0, y + h) - m.point(0.0, y - h)).normalize()
        ez = ex.cross(ey)
        origin = p - ey * y
        self.matrix = Matrix(ex.x, ey.x, ez.x, origin.x,
                             ex.y, ey.y, ez.y, origin.y,
                             ex.z, ey.z, ez.z, origin.z,
                             0, 0, 0, 1)
        # The material of the reference band lies from -k t to (1 - k) t
        # along its outward normal; ez may point the other way.
        n = band["n"]
        outward = Vector(n[0] * math.cos(self.phi0), n[0] * math.sin(self.phi0), n[1])
        self.zSign = 1.0 if ez.dot(outward) > 0.0 else -1.0
        # Sketches show the strip with the top of the roll up: "up" is
        # the global axis closest to the roll axis.
        rot = self.geo.localToShape().submatrix(3)
        axis = rot.multVec(Vector(0, 0, 1))
        up = max((Vector(0, 0, 1), Vector(0, 1, 0), Vector(1, 0, 0)),
                 key=lambda d: abs(axis.dot(d)))
        self.flipY = rot.multVec(ey).dot(up) < -1e-9

    def toShape(self):
        """Matrix from strip coordinates to shape coordinates."""
        return self.geo.localToShape().multiply(self.matrix)

    def flat(self):
        """(flat solid in shape coordinates, flat face at the origin,
        list of (bend line at the origin, bend angle))."""
        t, k = self.thickness, self.baseBand["k"]
        x0, x1 = self.x0, self.x0 + self.length
        face = Part.makeFace(Part.makePolygon([
            Vector(x0, 0, 0), Vector(x1, 0, 0), Vector(x1, self.width, 0),
            Vector(x0, self.width, 0), Vector(x0, 0, 0)]))
        if self.zSign > 0:
            solid = face.translated(Vector(0, 0, -k * t)).extrude(Vector(0, 0, t))
        else:
            solid = face.translated(Vector(0, 0, k * t)).extrude(Vector(0, 0, -t))
        solid.transformShape(self.toShape(), True)
        origin = face.translated(Vector(-x0, 0, 0))
        bends = []
        for b in self.bands:
            if b["kind"] != "A":
                continue
            mid = (b["y0"] + b["y1"]) / 2.0
            if self.flipY:
                mid = self.width - mid
            sign = 1.0 if b["concave"] else -1.0
            bends.append((Part.makeLine(Vector(0, mid, 0), Vector(self.length, mid, 0)),
                          (180.0 - math.degrees(b["angle"])) * sign))
        return solid, origin, bends

    def stripPoint(self, band, q):
        """Strip (x, y) of the point ``q`` (roll coordinates) of ``band``."""
        mapping = self.mapping(band)
        u, v = mapping.offsetSurface(0.0).parameter(q)
        x = (u - self.phi0) * self.refRadius / (self.uSign * self.xdir)
        if band["kind"] == "L":
            y = band["y0"] + v
        else:
            y = band["y0"] + (v - band["a0"]) * band["rho"]
        return x, y

    def _neutralFace(self, band, angles=None):
        """Neutral surface of ``band``; only between ``angles`` (around
        the axis, radians) when given."""
        sweep = math.radians(self.geo.sweep)
        lo, hi = sorted((self.phi0, self.phi0 + self.uSign * self.xdir * sweep))
        if self.place == "middle":
            lo, hi = self.phi0 - sweep / 2.0, self.phi0 + sweep / 2.0
        if angles is not None:
            # Angles of the surface parameter, around the middle of the strip.
            mid = (lo + hi) / 2.0
            a0, a1 = (mid + math.remainder(self.uSign * a - mid, 2.0 * math.pi)
                      for a in angles)
            lo, hi = max(lo, min(a0, a1)), min(hi, max(a0, a1))
            if hi <= lo:
                return None
        if band["kind"] == "L":
            v0, v1 = 0.0, band["y1"] - band["y0"]
        else:
            v0 = band["a0"]
            v1 = v0 + (band["y1"] - band["y0"]) / band["rho"]
        return self.mapping(band).offsetSurface(0.0).toShape(lo, hi, v0, v1)

    def _changedAngles(self, local, ideal):
        """Angle range (radians, roll coordinates, or None) and bounding
        box of the faces of ``local`` that are not faces of the ideal roll."""
        surfaces = [f.Surface for f in ideal.Faces]
        angles, box = [], None
        for face in local.Faces:
            umin, umax, vmin, vmax = face.ParameterRange
            p = face.valueAt((umin + umax) / 2.0, (vmin + vmax) / 2.0)
            onIdeal = False
            for surface in surfaces:
                try:
                    u, v = surface.parameter(p)
                except Exception:  # noqa: BLE001 (projection failure)
                    continue
                if surface.value(u, v).distanceToPoint(p) < 1e-6:
                    onIdeal = True
                    break
            if not onIdeal:
                box = face.BoundBox if box is None else box.united(face.BoundBox)
                for q in face.OuterWire.discretize(24):
                    if math.hypot(q.x, q.y) > 1e-9:
                        angles.append(math.atan2(q.y, q.x))
        if not angles:
            return None, box
        # Smallest arc holding all the angles.
        angles.sort()
        gaps = [(angles[(i + 1) % len(angles)] - a) % (2.0 * math.pi)
                for i, a in enumerate(angles)]
        i = max(range(len(gaps)), key=lambda j: gaps[j])
        start = angles[(i + 1) % len(angles)]
        span = 2.0 * math.pi - gaps[i]
        margin = math.radians(1.0)
        return (start - margin, start + span + margin), box

    def _flatEdge(self, band, edge):
        """Edge ``edge`` of the neutral surface of ``band`` laid on the
        strip (z = 0)."""
        n = max(8, int(edge.Length / 0.5))
        points = []
        period = 2.0 * math.pi * self.refRadius
        for q in edge.discretize(n):
            x, y = self.stripPoint(band, q)
            # The strip spans less than a turn: take the turn around its middle.
            x += round((self.x0 + self.length / 2.0 - x) / period) * period
            points.append(Vector(x, y, 0.0))
        a, b = points[0], points[-1]
        d = b - a
        line = d.Length > 1e-9 and all(
            (p - a).cross(d).Length / d.Length < 1e-6 for p in points[1:-1])
        if line:
            return Part.makeLine(a, b)
        curve = Part.BSplineCurve()
        curve.interpolate(points)
        return curve.toShape()

    def removedMaterial(self, shape):
        """Faces on the strip (z = 0, strip coordinates) of the material
        taken away from the rolled sheet in ``shape``, e.g. holes and
        cutouts made after it was rolled or on its flat."""
        ideal = self.geo.solid()
        tol = 1e-6 * max(ideal.Volume, 1.0)
        if abs(ideal.Volume - shape.Volume) < tol and len(ideal.Faces) == len(shape.Faces):
            return []
        toLocal = self.geo.localToShape().inverse()
        local = shape.transformed(toLocal)
        # Only the part of the strip around the changed faces is looked at.
        angles, box = self._changedAngles(local, ideal.transformed(toLocal))
        if angles is not None and angles[1] - angles[0] >= 2.0 * math.pi - 1e-9:
            angles = None
        if box is not None:
            box.enlarge(self.thickness)
        faces = []
        for band in self.bands:
            neutral = self._neutralFace(band, angles)
            if neutral is None or (box is not None and not box.intersect(neutral.BoundBox)):
                continue
            section = local.common(neutral)
            if abs(section.Area - neutral.Area) < 1e-6 * max(neutral.Area, 1.0):
                continue
            kept = []
            for face in section.Faces:
                wires = []
                for wire in face.Wires:
                    edges = [self._flatEdge(band, edge) for edge in wire.OrderedEdges]
                    try:
                        wires.append(Part.Wire(Part.__sortEdges__(edges)))
                    except Part.OCCError:
                        continue
                if wires:
                    kept.extend(Part.makeFace(wires, "Part::FaceMakerBullseye").Faces)
            # The strip area of ``neutral``, less what is left of it.
            edges = [self._flatEdge(band, edge) for edge in neutral.OuterWire.OrderedEdges]
            rect = Part.Face(Part.Wire(Part.__sortEdges__(edges)))
            cut = rect.cut(kept) if kept else rect
            faces.extend(f for f in cut.Faces if f.Area > 1e-9)
        if not faces and shape.Volume > ideal.Volume + tol:
            FreeCAD.Console.PrintWarning(
                "Material added to the rolled sheet is not in its flat strip\n")
        return faces

    def refold(self, flatShape):
        """Roll the (edited) strip ``flatShape`` back, band by band."""
        t = self.thickness
        local = flatShape.transformed(self.toShape().inverse())
        if not local.Solids:
            raise RollException("The flat shape does not lie on the unfolded strip")
        big = 4.0 * (self.length + self.width) + 100.0
        zlo, zhi = -2.0 * t, 2.0 * t
        pieces = []
        last = len(self.bands) - 1
        for i, band in enumerate(self.bands):
            y0 = band["y0"] if i > 0 else -big
            y1 = band["y1"] if i < last else big
            if band["kind"] == "A" and (i == 0 or i == last):
                y0, y1 = band["y0"], band["y1"]
            region = Part.makeBox(2.0 * big, y1 - y0, zhi - zlo, Vector(-big, y0, zlo))
            part = local.common(region)
            if not part.Solids:
                continue
            wires = part.slice(Vector(0, 0, 1), 0.0)
            if not wires:
                continue
            mapping = self.mapping(band)
            k = band["k"]
            for f in Part.makeFace(wires, "Part::FaceMakerBullseye").Faces:
                pieces.append(wrapFlatFace(f, mapping, -k * t, (1.0 - k) * t))
        if not pieces:
            raise RollException("The flat shape does not lie on the unfolded strip")
        result = pieces[0] if len(pieces) == 1 else pieces[0].fuse(pieces[1:], 1e-6)
        result = result.removeSplitter()
        result.transformShape(self.geo.localToShape(), True)
        return result.Solids[0] if len(result.Solids) == 1 else result


def rollStrip(obj, shape, faceName, kfactorFunc):
    """RollStrip of a rolled sheet with bends, or None when the part is
    a single cylinder or cone (or is not a Roll)."""
    if obj is None or not isRolledSheet(obj):
        return None
    roll = findObjectOfClass(obj, "SMRoll")
    if roll is None:
        return None
    geo = roll.Proxy.getRollGeometry(roll)
    reference = getattr(roll, "UnrollReference", "Selected face")
    face = shape.getElement(faceName) if faceName else None
    if not any(b is not None for b in geo.bends):
        # A single cylinder or cone unrolls exactly from its own face; a
        # cylinder unrolled from a seam face is the same strip.
        cylinder = all(abs(d[0]) < 1e-9 for d in geo.dirs)
        if face is None or not cylinder:
            return None
        strip = RollStrip(geo, kfactorFunc, reference, face)
        return strip if strip.place != "middle" else None
    return RollStrip(geo, kfactorFunc, reference, face)


def _rollFaceFor(shape, faceName):
    """A roll face to unroll when a seam face of a single cone (or any
    other face that is not a roll face) was selected."""
    if isRollFace(shape.getElement(faceName)):
        return faceName
    for i, f in enumerate(shape.Faces):
        if isRollFace(f):
            return f"Face{i + 1}"
    return faceName


def unrollPart(obj, shape, faceName, kfactorFunc):
    """Flat of a rolled sheet: (solid, flat face at the origin,
    thickness, list of (bend line, angle))."""
    strip = rollStrip(obj, shape, faceName, kfactorFunc)
    if strip is not None:
        solid, face, bends = strip.flat()
        try:
            cutouts = strip.removedMaterial(shape)
        except Part.OCCError as e:
            FreeCAD.Console.PrintWarning(
                f"The cutouts of the rolled sheet could not be laid flat: {e}\n")
            cutouts = []
        if cutouts:
            # The strip is made from the roll's parameters: cut the holes
            # and cutouts of the actual part out of it.
            t = strip.thickness
            prism = Part.makeCompound(cutouts).extrude(Vector(0, 0, 8.0 * t))
            prism.translate(Vector(0, 0, -4.0 * t))
            solid = solid.cut(prism.transformed(strip.toShape())).removeSplitter()
            solid = solid.Solids[0] if len(solid.Solids) == 1 else solid
            if strip.flipY:
                flipped = Matrix()
                flipped.scale(1.0, -1.0, 1.0)
                flipped.move(Vector(0, strip.width, 0))
                prism = prism.transformGeometry(flipped)
            prism.translate(Vector(-strip.x0, 0, 0))
            face = face.cut(prism)
            face = face.Faces[0] if len(face.Faces) == 1 else face
        return solid, face, strip.thickness, bends
    faceName = _rollFaceFor(shape, faceName) if isRolledSheet(obj) else faceName
    solid, face, thickness = unrollShape(shape, faceName, kfactorFunc)
    return solid, face, thickness, []


def refoldPart(obj, flatShape, shape, faceName, kfactorFunc):
    strip = rollStrip(obj, shape, faceName, kfactorFunc)
    if strip is not None:
        result = strip.refold(flatShape)
    else:
        faceName = _rollFaceFor(shape, faceName) if isRolledSheet(obj) else faceName
        result = refoldShape(flatShape, shape, faceName, kfactorFunc)
    return restoreSplitEdges(result, shape)


###################################################################################################
# Object class
###################################################################################################

class SMRoll:
    """Parametric rolled cylinder or cone."""

    def __init__(self, obj):
        self.addVerifyProperties(obj)
        obj.Proxy = self

    def addVerifyProperties(self, obj):
        SheetMetalTools.smAddEnumProperty(obj, "RollType",
            translate("SMRoll", "Shape of the roll", "Property"),
            roll_types, defval="Cylinder")
        SheetMetalTools.smAddLengthProperty(obj, "Thickness",
            translate("SMRoll", "Thickness of sheetmetal", "Property"), 2.0)
        SheetMetalTools.smAddLengthProperty(obj, "Diameter",
            translate("SMRoll", "Diameter of the roll (bottom diameter of a cone)", "Property"),
            100.0)
        SheetMetalTools.smAddLengthProperty(obj, "TopDiameter",
            translate("SMRoll", "Top diameter of a cone", "Property"), 60.0)
        SheetMetalTools.smAddEnumProperty(obj, "DiameterReference",
            translate("SMRoll", "Sheet surface the diameters are measured on", "Property"),
            diameter_references, defval="Inside")
        SheetMetalTools.smAddLengthProperty(obj, "Height",
            translate("SMRoll", "Height of the roll along its axis", "Property"), 80.0)
        SheetMetalTools.smAddEnumProperty(obj, "DefineBy",
            translate("SMRoll", "Value that defines the roll: the seam gap (the rolled "
                      "angle is computed) or the rolled angle (the seam gap is computed)",
                      "Property"),
            define_by_types, defval="Seam gap")
        SheetMetalTools.smAddAngleProperty(obj, "Angle",
            translate("SMRoll", "Rolled angle, 360 for a closed roll. Computed from the "
                      "seam gap when DefineBy is 'Seam gap'", "Property"), 360.0)
        SheetMetalTools.smAddLengthProperty(obj, "Gap",
            translate("SMRoll", "Seam gap, measured on the neutral surface at the start of "
                      "the profile. Computed from the angle when DefineBy is 'Rolled angle'",
                      "Property"), 1.0)
        SheetMetalTools.smAddFloatProperty(obj, "KFactor",
            translate("SMRoll", "K-factor (ANSI) used to place the seam gap", "Property"), 0.5)
        SheetMetalTools.smAddProperty(obj, "App::PropertyLink", "Sketch",
            translate("SMRoll", "Sketch with the roll profile (lines) and, optionally, a "
                      "construction line as roll axis. When set, it replaces the "
                      "type, diameters and height", "Property"))
        SheetMetalTools.smAddLengthProperty(obj, "Radius",
            translate("SMRoll", "Inside bend radius at the corners of a sketch profile",
                      "Property"), 1.0)
        if not hasattr(obj, "BendRadii"):
            SheetMetalTools.smAddProperty(obj, "App::PropertyFloatList", "BendRadii",
                translate("SMRoll", "Inside radius of single bends of a sketch profile, one "
                          "value per bend from the start of the profile (bend 1, 2, ...). "
                          "A negative value uses Radius", "Property"))
        SheetMetalTools.smAddBoolProperty(obj, "Reversed",
            translate("SMRoll", "Roll the sketch profile the other way around the axis",
                      "Property"), False)
        SheetMetalTools.smAddEnumProperty(obj, "UnrollReference",
            translate("SMRoll", "Radius that gives the length of the flat strip of a profile "
                      "with bends: the neutral radius of the face selected for Unfold, "
                      "or of the centroid of the profile", "Property"),
            unroll_references, defval="Selected face")

    def getElementMapVersion(self, _fp, ver, _prop, restored):
        if not restored:
            return smElementMapVersion + ver
        return None

    def onChanged(self, fp, prop):
        if prop == "DefineBy" and hasattr(fp, "Gap"):
            byGap = fp.DefineBy == "Seam gap"
            fp.setEditorMode("Gap", 0 if byGap else 1)    # 1 = read only
            fp.setEditorMode("Angle", 1 if byGap else 0)
        if prop not in ("RollType", "Sketch") or not hasattr(fp, "Reversed"):
            return
        fromSketch = fp.Sketch is not None
        for name in ("RollType", "Diameter", "Height"):
            fp.setEditorMode(name, 2 if fromSketch else 0)
        fp.setEditorMode("TopDiameter", 0 if fp.RollType == "Cone" and not fromSketch else 2)
        fp.setEditorMode("Reversed", 0 if fromSketch else 2)
        fp.setEditorMode("Radius", 0 if fromSketch else 2)
        fp.setEditorMode("BendRadii", 0 if fromSketch else 2)

    def getRollGeometry(self, fp):
        self.addVerifyProperties(fp)
        if fp.DefineBy == "Seam gap":
            angle, gap = 360.0, fp.Gap.Value
        else:
            angle, gap = fp.Angle.Value, 0.0
        if fp.Sketch is not None:
            return rollGeometryFromSketch(fp.Sketch,
                                          thickness=fp.Thickness.Value,
                                          angle=angle,
                                          gap=gap,
                                          reference=fp.DiameterReference,
                                          kfactor=fp.KFactor,
                                          reversed_=fp.Reversed,
                                          radius=fp.Radius.Value,
                                          radii=list(fp.BendRadii))
        if fp.Thickness.Value <= eps:
            raise RollException("The thickness must be greater than zero")
        return rollGeometry(type_=fp.RollType,
                            thickness=fp.Thickness.Value,
                            diameter=fp.Diameter.Value,
                            topDiameter=fp.TopDiameter.Value,
                            height=fp.Height.Value,
                            angle=angle,
                            gap=gap,
                            reference=fp.DiameterReference,
                            kfactor=fp.KFactor)

    def execute(self, fp):
        geo = self.getRollGeometry(fp)
        # Show the value that follows from the one that defines the roll.
        if fp.DefineBy == "Seam gap":
            if abs(fp.Angle.Value - geo.sweep) > 1e-9:
                fp.Angle = geo.sweep
        elif abs(fp.Gap.Value - geo.gap) > 1e-9:
            fp.Gap = geo.gap
        fp.Shape = geo.solid()


class SMRefold:
    """Folds an edited flat pattern back into the part it came from.

    Unfold a sheet metal part (or a rolled sheet), change the flat
    (holes, cutouts, tabs...), then Refold: the flat is bent back with
    the same K-factor the Unfold used.
    """

    def __init__(self, obj, flat, unfold):
        self.addVerifyProperties(obj)
        obj.Flat = flat
        obj.Unfold = unfold
        obj.Proxy = self

    def addVerifyProperties(self, obj):
        SheetMetalTools.smAddProperty(obj, "App::PropertyLink", "Flat",
            translate("SMRefold", "Flat sheet to roll back (the Unfold, or a feature "
                      "made on it)", "Property"))
        SheetMetalTools.smAddProperty(obj, "App::PropertyLink", "Unfold",
            translate("SMRefold", "Unfold the flat comes from",
                      "Property"))

    def getElementMapVersion(self, _fp, ver, _prop, restored):
        if not restored:
            return smElementMapVersion + ver
        return None

    def execute(self, fp):
        self.addVerifyProperties(fp)
        unfold = fp.Unfold
        if unfold is None or fp.Flat is None:
            raise RollException("Refold needs a flat sheet and its Unfold")
        baseObj, baseFace = unfoldBase(unfold)
        rollShape = baseObj.Shape.transformed(baseObj.Placement.toMatrix().inverse())
        if isRollPart(baseObj, rollShape, baseFace):
            kfactorFunc = unfold.Proxy.rollKFactorFunction(unfold)
            fp.Shape = forwardSolids(
                refoldPart(baseObj, fp.Flat.Shape, rollShape, baseFace, kfactorFunc))
        else:
            import SheetMetalRefold

            bac = SheetMetalRefold.bendAllowance(unfold, rollShape, baseFace)
            fp.Shape = forwardSolids(
                SheetMetalRefold.refold(fp.Flat.Shape, rollShape, baseFace, bac))


def isRollPart(obj, shape, faceName):
    """True when the face belongs to a rolled sheet (it is unfolded by
    unrolling it, not with the bend unfolder)."""
    return isRollFace(shape.getElement(faceName)) or isRolledSheet(obj)


def _historyBase(item):
    """The object ``item`` was made from, or None."""
    for attr in ("BaseFeature", "Base", "baseObject"):
        value = getattr(item, attr, None)
        names = []
        if isinstance(value, (tuple, list)):
            if not value:
                continue
            names = value[1] if len(value) > 1 else []
            value = value[0]
        if value is None or not hasattr(value, "Name"):
            continue
        if value.TypeId == "PartDesign::Body":
            # A link to a face of a Body feature ("Feature.FaceN").
            feature = None
            if names:
                feature, _sub = SheetMetalTools.smGetSubElementName(names[0])
            return feature if feature is not None else value.Tip
        return value
    return None


def isRolledSheet(obj):
    """True when ``obj`` holds a rolled sheet: a Roll is in its history
    and it was not unfolded since (a Refold of a rolled sheet rolls it
    again)."""
    seen = set()
    item = obj
    while item is not None and item.Name not in seen:
        seen.add(item.Name)
        name = _proxyName(item)
        if name == "SMRoll":
            return True
        if name == "SMUnfoldFeature":
            return False
        if name == "SMRefoldFeature" and getattr(item, "UnfoldFeature", None) is not None:
            item = item.UnfoldFeature.BaseFeature
        elif name == "SMRefold" and getattr(item, "Unfold", None) is not None:
            item = unfoldBase(item.Unfold)[0]
        else:
            item = _historyBase(item)
    return False


def _bodyShape(obj):
    """Shape of a Body feature, in Body coordinates (a PartDesign feature
    can carry the placement of a primitive or sketch, which must not be
    undone)."""
    return obj.Shape.copy()


def _kfactorFunction(obj):
    """K-factor function from KFactor / KFactorStandard / MaterialSheet."""
    import SheetMetalUnfoldCmd

    return SheetMetalUnfoldCmd.SMUnfold.rollKFactorFunction(None, obj)


unfold_feature_settings = ("KFactor", "KFactorStandard", "MaterialSheet")


class SMUnfoldFeature:
    """Unfold step inside a PartDesign Body.

    The Unfold command keeps making its own flat object; when the part
    is the tip of a Body it also adds this feature at the tip, so the
    flat can be worked on with PartDesign tools (holes, pockets...) and
    folded back with a Refold feature.  It takes its K-factor settings from the
    Unfold when the Unfold task is accepted, and they can be edited here
    afterwards.
    """

    def __init__(self, obj, faceName, settingsFrom=None):
        self.addVerifyProperties(obj)
        obj.FaceName = faceName
        if settingsFrom is not None:
            copyUnfoldSettings(settingsFrom, obj)
        obj.Proxy = self

    def addVerifyProperties(self, obj):
        SheetMetalTools.smAddStringProperty(obj, "FaceName",
            translate("SMUnfoldFeature", "Face of the base feature the flat lies on "
                      "(for a rolled sheet, its inside or outside face)", "Property"), "")
        SheetMetalTools.smAddFloatProperty(obj, "KFactor",
            translate("SMUnfoldFeature", "K-factor", "Property"), 0.5)
        SheetMetalTools.smAddEnumProperty(obj, "KFactorStandard",
            translate("SMUnfoldFeature", "K-factor standard", "Property"),
            ["ansi", "din"], defval="ansi")
        SheetMetalTools.smAddStringProperty(obj, "MaterialSheet",
            translate("SMUnfoldFeature", "Material definition sheet, or _manual", "Property"),
            "_manual")

    def getElementMapVersion(self, _fp, ver, _prop, restored):
        if not restored:
            return smElementMapVersion + ver
        return None

    def execute(self, fp):
        self.addVerifyProperties(fp)
        if fp.BaseFeature is None:
            raise RollException("The unfold feature needs a base feature")
        shape = _bodyShape(fp.BaseFeature)
        if isRollPart(fp.BaseFeature, shape, fp.FaceName):
            solid, _flat, _t, _bends = unrollPart(fp.BaseFeature, shape, fp.FaceName,
                                                  _kfactorFunction(fp))
        else:
            import SheetMetalRefold

            bac = SheetMetalRefold.bendAllowance(fp, shape, fp.FaceName)
            solid = SheetMetalRefold.unfoldInPlace(shape, fp.FaceName, bac)
        fp.Shape = forwardSolids(solid)


def copyUnfoldSettings(source, target):
    for name in unfold_feature_settings:
        value = getattr(source, name)
        if getattr(target, name) != value:
            setattr(target, name, value)


class SMRefoldFeature:
    """Refold step inside a PartDesign Body: folds the (edited) flat at
    the tip back, using the face and K-factor of an Unfold feature."""

    def __init__(self, obj, unfoldFeature):
        self.addVerifyProperties(obj)
        obj.UnfoldFeature = unfoldFeature
        obj.Proxy = self

    def addVerifyProperties(self, obj):
        SheetMetalTools.smAddProperty(obj, "App::PropertyLink", "UnfoldFeature",
            translate("SMRefoldFeature", "Unfold feature of this Body to roll back",
                      "Property"))

    def getElementMapVersion(self, _fp, ver, _prop, restored):
        if not restored:
            return smElementMapVersion + ver
        return None

    def execute(self, fp):
        self.addVerifyProperties(fp)
        uf = fp.UnfoldFeature
        if fp.BaseFeature is None or uf is None or uf.BaseFeature is None:
            raise RollException("The refold feature needs an unfold feature before it")
        fp.Shape = forwardSolids(refoldBodyFlat(uf, _bodyShape(fp.BaseFeature)))


###################################################################################################
# Gui code
###################################################################################################

if SheetMetalTools.isGuiLoaded():
    from PySide import QtCore, QtGui

    Gui = FreeCAD.Gui

    class SMRollViewProvider(SheetMetalTools.SMViewProvider):
        def getIcon(self):
            return os.path.join(icons_path, "SheetMetal_Roll.svg")

        def claimChildren(self):
            sketch = getattr(self.Object, "Sketch", None)
            return [sketch] if sketch is not None else []

        def getTaskPanel(self, obj):
            return SMRollTaskPanel(obj)

    class SMRollTaskPanel:
        """Task panel for the roll command."""

        def __init__(self, obj):
            QtCore.QDir.addSearchPath("Icons", icons_path)
            self.obj = obj
            self.form = SheetMetalTools.taskLoadUI("RollPanel.ui")
            obj.Proxy.addVerifyProperties(obj)
            refresh = self.refreshComputed
            SheetMetalTools.taskConnectEnum(obj, self.form.rollType, "RollType",
                                            self.typeChanged)
            SheetMetalTools.taskConnectEnum(obj, self.form.diameterReference,
                                            "DiameterReference", refresh)
            SheetMetalTools.taskConnectEnum(obj, self.form.defineBy, "DefineBy",
                                            self.defineByChanged)
            for spin, prop in ((self.form.thicknessSpin, "Thickness"),
                               (self.form.diameterSpin, "Diameter"),
                               (self.form.topDiameterSpin, "TopDiameter"),
                               (self.form.heightSpin, "Height"),
                               (self.form.angleSpin, "Angle"),
                               (self.form.gapSpin, "Gap"),
                               (self.form.kFactorSpin, "KFactor"),
                               (self.form.radiusSpin, "Radius")):
                SheetMetalTools.taskConnectSpin(obj, spin, prop, refresh)
            SheetMetalTools.taskConnectCheck(obj, self.form.reversedCheck, "Reversed",
                                             self.refreshBends)
            self.bendTable = _BendTable(obj, self.form.bendTable)
            self.defineByChanged()
            self.form.sketchName.setText(obj.Sketch.Label if obj.Sketch is not None else "")
            self.typeChanged()

        def defineByChanged(self, _value=None):
            byGap = self.form.defineBy.currentIndex() == define_by_types.index("Seam gap")
            # Both values stay visible; the computed one is read only.
            self.form.gapSpin.setReadOnly(not byGap)
            self.form.angleSpin.setReadOnly(byGap)
            self.form.gapSpin.setEnabled(byGap)
            self.form.angleSpin.setEnabled(not byGap)
            self.refreshComputed()

        def refreshBends(self, _value=None):
            if hasattr(self, "bendTable"):
                self.bendTable.refresh()

        def refreshComputed(self, _value=None):
            """Show the computed gap or angle after a recompute."""
            self.refreshBends()
            for spin, prop in ((self.form.angleSpin, "Angle"), (self.form.gapSpin, "Gap")):
                if spin.isEnabled():
                    continue
                spin.blockSignals(True)
                spin.setProperty("value", getattr(self.obj, prop))
                spin.blockSignals(False)

        def typeChanged(self, _value=None):
            self.refreshComputed()
            fromSketch = self.obj.Sketch is not None
            isCone = self.form.rollType.currentIndex() == roll_types.index("Cone")
            for name in ("rollType", "diameterSpin", "heightSpin", "topDiameterSpin"):
                getattr(self.form, name).setVisible(not fromSketch)
            for name in ("rollTypeLabel", "diameterLabel", "heightLabel", "topDiameterLabel"):
                getattr(self.form, name).setVisible(not fromSketch)
            self.form.topDiameterSpin.setEnabled(isCone)
            self.form.topDiameterLabel.setEnabled(isCone)
            self.form.reversedCheck.setVisible(fromSketch)
            self.form.radiusSpin.setVisible(fromSketch)
            self.form.radiusLabel.setVisible(fromSketch)
            self.form.reversedLabel.setVisible(fromSketch)
            self.form.groupBends.setVisible(fromSketch)
            self.form.diameterReferenceLabel.setText(
                translate("SheetMetal", "Sketch line is") if fromSketch
                else translate("SheetMetal", "Diameters measured on"))

        def isAllowedAlterSelection(self):
            return True

        def isAllowedAlterView(self):
            return True

        def accept(self):
            self.bendTable.close()
            return SheetMetalTools.taskAccept(self)

        def reject(self):
            self.bendTable.close()
            return SheetMetalTools.taskReject(self)

    class _BendTable:
        """Bends of a sketch roll in a table: a row shows its bend in the
        3D view, a bend picked in the 3D view selects its row, and the
        radius or diameter of a single bend can be changed."""

        RADIUS, DIAMETER = 2, 3

        def __init__(self, obj, table):
            self.obj, self.table = obj, table
            self.busy = False
            self.faces = {}
            table.verticalHeader().setVisible(False)
            header = table.horizontalHeader()
            header.setSectionResizeMode(QtGui.QHeaderView.Stretch)
            header.setSectionResizeMode(0, QtGui.QHeaderView.ResizeToContents)
            for col, tip in ((self.RADIUS, translate("SheetMetal", "Inside radius of the bend")),
                             (self.DIAMETER, translate("SheetMetal",
                                                       "Inside diameter of the bend (2 x radius)"))):
                headerItem = table.horizontalHeaderItem(col)
                if headerItem is not None:
                    headerItem.setToolTip(tip)
            table.itemSelectionChanged.connect(self.rowSelected)
            self.zoomCheck = table.parent().findChild(QtGui.QCheckBox, "zoomToBend")
            if self.zoomCheck is not None:
                self.zoomCheck.setChecked(SheetMetalTools.params.GetBool("rollZoomToBend", True))
                self.zoomCheck.toggled.connect(self.zoomChanged)
            table.itemChanged.connect(self.itemChanged)
            Gui.Selection.addObserver(self)
            self.refresh()

        def close(self):
            try:
                Gui.Selection.removeObserver(self)
            except Exception:
                pass

        def geometry(self):
            try:
                return self.obj.Proxy.getRollGeometry(self.obj)
            except Exception:
                return None

        def refresh(self):
            if self.obj.Sketch is None:
                return
            geo = self.geometry()
            bends = geo.realBends() if geo is not None else []
            overrides = list(self.obj.BendRadii)
            self.faces = geo.bendFaces(self.obj.Shape) if geo is not None else {}
            self.busy = True
            selected = self.currentNumber()
            self.table.setRowCount(len(bends))
            for row, bend in enumerate(bends):
                n = bend["number"]
                own = n <= len(overrides) and overrides[n - 1] >= 0.0
                cells = (str(n), f"{math.degrees(bend['angle']):.2f}°",
                         f"{bend['radius']:.3f}", f"{2.0 * bend['radius']:.3f}")
                for col, text in enumerate(cells):
                    item = QtGui.QTableWidgetItem(text)
                    item.setData(QtCore.Qt.UserRole, n)
                    if col < self.RADIUS:
                        item.setFlags(item.flags() & ~QtCore.Qt.ItemIsEditable)
                    else:
                        font = item.font()
                        font.setBold(own)
                        item.setFont(font)
                        item.setToolTip(translate("SheetMetal", "Own radius of this bend")
                                        if own else
                                        translate("SheetMetal", "Uses the bend radius"))
                    self.table.setItem(row, col, item)
                if n == selected:
                    self.table.selectRow(row)
            rows = max(1, len(bends))
            self.table.setFixedHeight(self.table.horizontalHeader().height() + 4
                                      + sum(self.table.rowHeight(r) for r in range(rows))
                                      if bends else 60)
            self.busy = False

        def currentNumber(self):
            items = self.table.selectedItems()
            return items[0].data(QtCore.Qt.UserRole) if items else None

        def rowSelected(self):
            if self.busy:
                return
            n = self.currentNumber()
            if n is None:
                return
            self.busy = True
            Gui.Selection.clearSelection()
            for name in self.faces.get(n, []):
                Gui.Selection.addSelection(self.obj, name)
            self.busy = False
            if self.zoomCheck is None or self.zoomCheck.isChecked():
                self.focusBend(n)

        def zoomChanged(self, checked):
            SheetMetalTools.params.SetBool("rollZoomToBend", checked)
            if checked and self.currentNumber() is not None:
                self.focusBend(self.currentNumber())

        def bendView(self, n):
            """(point, size): the part of bend ``n`` nearest to the viewer
            and the size of the region to show around it."""
            names = self.faces.get(n)
            geo = self.geometry()
            if not names or geo is None or Gui.ActiveDocument is None:
                return None
            view = Gui.ActiveDocument.ActiveView
            if not hasattr(view, "getViewDirection"):
                return None
            toGlobal = self.obj.getGlobalPlacement().multiply(self.obj.Placement.inverse())
            direction = view.getViewDirection()
            best = None
            for name in names:
                face = self.obj.Shape.getElement(name).transformed(toGlobal.toMatrix())
                umin, umax, vmin, vmax = face.ParameterRange
                for i in range(73):
                    for j in range(1, 8):
                        p = face.valueAt(umin + (umax - umin) * i / 72.0,
                                         vmin + (vmax - vmin) * j / 8.0)
                        depth = p.dot(direction)
                        if best is None or depth < best[0]:
                            best = (depth, p)
            bend = next(b for b in geo.realBends() if b["number"] == n)
            xs = [q[0] for q in geo.points]
            zs = [q[1] for q in geo.points]
            profile = math.hypot(max(xs) - min(xs), max(zs) - min(zs))
            size = max(14.0 * (bend["radius"] + geo.thickness), 0.6 * profile)
            return best[1], min(size, profile + 4.0 * geo.thickness)

        def focusBend(self, n):
            """Bring bend ``n`` to the middle of the 3D view, zoomed in."""
            try:
                target = self.bendView(n)
                if target is None:
                    return
                point, size = target
                view = Gui.ActiveDocument.ActiveView
                if hasattr(view, "stopAnimating"):
                    view.stopAnimating()
                cam = view.getCameraNode()
                direction = view.getViewDirection()
                ortho = cam.getTypeId().getName() == "OrthographicCamera"
                start = FreeCAD.Vector(*cam.position.getValue().getValue())
                if ortho:
                    distance = cam.focalDistance.getValue()
                    h0, h1 = cam.height.getValue(), size
                else:
                    distance = size / (2.0 * math.tan(cam.heightAngle.getValue() / 2.0))
                    h0 = h1 = None
                end = point - direction * distance
                f0 = cam.focalDistance.getValue()
            except Exception as error:
                FreeCAD.Console.PrintLog(f"Roll: can not zoom to the bend: {error}\n")
                return
            steps = 12
            self.zoomStep = 0

            def step():
                self.zoomStep += 1
                t = self.zoomStep / steps
                t = t * t * (3.0 - 2.0 * t)
                try:
                    pos = start + (end - start) * t
                    cam.position.setValue(pos.x, pos.y, pos.z)
                    cam.focalDistance.setValue(f0 + (distance - f0) * t)
                    if ortho:
                        cam.height.setValue(h0 + (h1 - h0) * t)
                except Exception:
                    return
                if self.zoomStep < steps:
                    QtCore.QTimer.singleShot(16, step)
            step()

        def addSelection(self, doc, objName, sub, _pnt):
            """Selection observer: a bend face picked in the 3D view."""
            if self.busy or objName != self.obj.Name or not sub.startswith("Face"):
                return
            for n, names in self.faces.items():
                if sub in names:
                    for row in range(self.table.rowCount()):
                        if self.table.item(row, 0).data(QtCore.Qt.UserRole) == n:
                            self.busy = True
                            self.table.selectRow(row)
                            self.busy = False
                            return

        def itemChanged(self, item):
            if self.busy or item.column() not in (self.RADIUS, self.DIAMETER):
                return
            n = item.data(QtCore.Qt.UserRole)
            text = item.text().strip().replace(",", ".")
            for unit in ("mm",):
                text = text.replace(unit, "").strip()
            overrides = list(self.obj.BendRadii)
            overrides += [-1.0] * (n - len(overrides))
            if text == "":
                overrides[n - 1] = -1.0
            else:
                try:
                    value = float(text)
                except ValueError:
                    self.refresh()
                    return
                if item.column() == self.DIAMETER:
                    value /= 2.0
                if value < 0.0:
                    self.refresh()
                    return
                overrides[n - 1] = value
            while overrides and overrides[-1] < 0.0:
                overrides.pop()
            previous = list(self.obj.BendRadii)
            self.obj.BendRadii = overrides
            if self.geometry() is None:
                # The radius does not fit: keep the previous one.
                self.obj.BendRadii = previous
                message = translate("SheetMetal",
                                    "The radius of bend {} does not fit its lines").format(n)
                FreeCAD.Console.PrintWarning(message + "\n")
                self.showMessage(message)
            else:
                self.showMessage(None)
                self.obj.recompute()
            self.refresh()

        def showMessage(self, message):
            hint = self.table.parent().findChild(QtGui.QLabel, "bendHint")
            if hint is None:
                return
            if not hasattr(self, "hintText"):
                self.hintText = hint.text()
            hint.setStyleSheet("color: #c0392b;" if message else "")
            hint.setText(message if message else self.hintText)

    class SMRollCommandClass:
        """Create a rolled cylinder or cone."""

        def GetResources(self):
            return {
                "Pixmap": os.path.join(icons_path, "SheetMetal_Roll.svg"),
                "MenuText": translate("SheetMetal", "Rolled Sheet"),
                "Accel": "R, L",
                "ToolTip": translate(
                    "SheetMetal",
                    "Create a rolled sheet in the active Body.\n"
                    "With a sketch selected, its lines are rolled around its first\n"
                    "construction line (or its vertical axis).\n"
                    "Without a sketch, a cylinder or cone is created by size.\n"
                    "Corners of the sketch profile get bends like Make Wall.\n"
                    "Select the inside or outside face of a cylindrical or conical\n"
                    "part and use Unfold to get its K-factor based flat blank.",
                ),
            }

        def Activated(self):
            doc = FreeCAD.ActiveDocument
            sketch = None
            for sel in Gui.Selection.getSelection():
                if SheetMetalTools.smIsSketchObject(sel):
                    sketch = sel
                    break
            activeBody = _activeBody()
            if activeBody is None:
                return
            if sketch is not None and not SheetMetalTools.smIsOperationLegal(activeBody, sketch):
                return
            doc.openTransaction("Roll")
            obj = doc.addObject("PartDesign::FeaturePython", "Roll")
            activeBody.addObject(obj)
            SMRoll(obj)
            SMRollViewProvider(obj.ViewObject)
            if sketch is not None:
                obj.Sketch = sketch
                sketch.ViewObject.Visibility = False
            doc.recompute()
            dialog = SMRollTaskPanel(obj)
            SheetMetalTools.updateTaskTitleIcon(dialog)
            Gui.Control.showDialog(dialog)

        def IsActive(self):
            # Like the other sheet metal tools, it works in the active Body.
            return _activeBody() is not None

    def _activeBody():
        if FreeCAD.ActiveDocument is None or Gui.ActiveDocument is None:
            return None
        view = Gui.ActiveDocument.ActiveView
        if not hasattr(view, "getActiveObject"):
            return None
        return view.getActiveObject("pdbody")

    Gui.addCommand("SheetMetal_Roll", SMRollCommandClass())

    class SMRefoldViewProvider(SheetMetalTools.SMViewProvider):
        def getIcon(self):
            return os.path.join(icons_path, "SheetMetal_Refold.svg")

        def claimChildren(self):
            flat = getattr(self.Object, "Flat", None)
            return [flat] if flat is not None else []

        def setEdit(self, vobj, mode):
            return False

    class SMUnfoldFeatureViewProvider(SheetMetalTools.SMViewProvider):
        def getIcon(self):
            return os.path.join(icons_path, "SheetMetal_Unfold.svg")

        def claimChildren(self):
            return []

        def setEdit(self, vobj, mode):
            return False

    class SMRefoldCommandClass:
        """Roll an edited flat pattern back onto its rolled sheet."""

        def GetResources(self):
            return {
                "Pixmap": os.path.join(icons_path, "SheetMetal_Refold.svg"),
                "MenuText": translate("SheetMetal", "Refold"),
                "ToolTip": translate(
                    "SheetMetal",
                    "Fold an unfolded part back.\n"
                    "1. Unfold the part (in a Body, it can also add an Unfold feature).\n"
                    "2. Add holes, cutouts or tabs to the flat.\n"
                    "3. Select the flat (or the Body tip) and use Refold.",
                ),
            }

        def Activated(self):
            flat = Gui.Selection.getSelection()[0]
            body = SheetMetalTools.smGetParentBody(flat)
            unfoldFeature = openUnfoldFeature(flat) if body is not None else None
            if unfoldFeature is not None:
                if body.Tip is not flat:
                    SheetMetalTools.smWarnDialog(translate(
                        "SheetMetal", "Select the tip of the Body to refold it."))
                    return
                doc = FreeCAD.ActiveDocument
                doc.openTransaction("Refold")
                obj = body.newObject("PartDesign::FeaturePython", "Refold")
                SMRefoldFeature(obj, unfoldFeature)
                SMRefoldViewProvider(obj.ViewObject)
                keepShowing(flat, obj)
                doc.recompute()
                showResult(flat, obj)
                doc.commitTransaction()
                return
            unfold = findObjectOfClass(flat, "SMUnfold")
            if unfold is None:
                SheetMetalTools.smWarnDialog(translate(
                    "SheetMetal", "Select an Unfold, or a feature made on it."))
                return
            doc = FreeCAD.ActiveDocument
            doc.openTransaction("Refold")
            obj = doc.addObject("Part::FeaturePython", "Refold")
            SMRefold(obj, flat, unfold)
            SMRefoldViewProvider(obj.ViewObject)
            doc.recompute()
            if obj.isValid():
                flat.ViewObject.Visibility = False
            doc.commitTransaction()

        def IsActive(self):
            sel = Gui.Selection.getSelection()
            return len(sel) == 1 and (
                openUnfoldFeature(sel[0]) is not None
                or _proxyName(sel[0]) == "SMUnfold"
                or (SheetMetalTools.smGetParentBody(sel[0]) is None
                    and findObjectOfClass(sel[0], "SMUnfold") is not None))

    Gui.addCommand("SheetMetal_Refold", SMRefoldCommandClass())

    def keepShowing(previous, feature):
        """Keep showing the ``previous`` tip of the Body while the new
        ``feature`` is computed, so the part does not disappear."""
        previous.ViewObject.Visibility = True
        feature.ViewObject.Visibility = False

    def showResult(previous, feature):
        """Show ``feature`` in place of ``previous`` once it is computed."""
        if feature.Shape.isNull() or "Invalid" in feature.State:
            feature.ViewObject.Visibility = True
            return
        feature.ViewObject.Visibility = True
        previous.ViewObject.Visibility = False

    def canAddUnfoldFeature(selobj, subName):
        """True when an Unfold feature can be added for the face
        ``subName`` of ``selobj``: selobj is the tip of its Body."""
        body = SheetMetalTools.smGetParentBody(selobj)
        if body is None or body.Tip is not selobj:
            return False
        _obj, faceName = SheetMetalTools.smGetSubElementName(subName)
        if not isRollPart(selobj, selobj.Shape, faceName):
            try:
                import SheetMetalNewUnfolder  # noqa: F401 (needs networkx)
            except ImportError:
                return False
        return True

    def addUnfoldFeature(unfold, selobj, subName):
        """Add an Unfold feature at the tip of selobj's Body (when selobj
        is that tip). Returns the feature or None.

        The Unfold object (outside the Body) remembers the feature by
        name only: a link would make the Body depend on itself.
        """
        if not canAddUnfoldFeature(selobj, subName):
            return None
        body = SheetMetalTools.smGetParentBody(selobj)
        _obj, faceName = SheetMetalTools.smGetSubElementName(subName)
        feature = body.newObject("PartDesign::FeaturePython", "UnfoldFeature")
        SMUnfoldFeature(feature, faceName, unfold)
        SMUnfoldFeatureViewProvider(feature.ViewObject)
        SheetMetalTools.smAddStringProperty(unfold, "BodyUnfoldFeature",
            translate("SMUnfold", "Unfold feature in the Body that follows these "
                      "settings", "Property"), feature.Name)
        unfold.setEditorMode("BodyUnfoldFeature", 1)
        return feature
