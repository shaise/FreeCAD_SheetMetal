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
    inner, outer = _profileLines(type_, diameter, topDiameter, height, thickness, reference)
    inner, outer = list(inner), list(outer)
    sweep = _sweepAngle(inner, outer, angle, gap, kfactor)
    shell = _revolveProfile(inner, outer, sweep)
    if sweep < 360.0:
        shell.rotate(Vector(), Vector(0, 0, 1), (360.0 - sweep) / 2.0)
    return shell


def _offsetPolyline(points, normals, distance):
    """Offset an open (r, z) polyline, joining segments at sharp corners."""
    def add(p, n, d):
        return (p[0] + d * n[0], p[1] + d * n[1])

    result = [add(points[0], normals[0], distance)]
    for i in range(1, len(points) - 1):
        n0, n1 = normals[i - 1], normals[i]
        a = add(points[i], n0, distance)
        b = add(points[i], n1, distance)
        # Directions of the two offset lines.
        d0 = (-n0[1], n0[0])
        d1 = (-n1[1], n1[0])
        det = d0[0] * d1[1] - d0[1] * d1[0]
        if abs(det) < 1e-12:
            result.append(b)
            continue
        t = ((b[0] - a[0]) * d1[1] - (b[1] - a[1]) * d1[0]) / det
        result.append((a[0] + t * d0[0], a[1] + t * d0[1]))
    result.append(add(points[-1], normals[-1], distance))
    return result


def _profileFromPoints(points, thickness, reference):
    """Inner and outer polylines of a sheet whose reference surface is
    the (r, z) polyline ``points``.

    The outside of the sheet is the side away from the axis.  Segments
    square to the axis (flat rings) take the side of the rest of the
    profile.
    """
    points = [tuple(p) for p in points]
    if len(points) < 2:
        raise RollException("The roll profile needs at least one line")

    def normals_of(pts):
        normals = []
        for (r0, z0), (r1, z1) in zip(pts[:-1], pts[1:]):
            length = math.hypot(r1 - r0, z1 - z0)
            if length < eps:
                raise RollException("The roll profile has a zero length line")
            normals.append(((z1 - z0) / length, -(r1 - r0) / length))
        return normals

    normals = normals_of(points)
    weight = sum(n[0] * math.hypot(b[0] - a[0], b[1] - a[1])
                 for n, a, b in zip(normals, points[:-1], points[1:]))
    if weight < 0.0:
        points.reverse()
        normals = normals_of(points)
    shift = -_reference_offset[reference] * thickness
    inner = _offsetPolyline(points, normals, shift)
    outer = _offsetPolyline(points, normals, shift + thickness)
    if min(r for r, _z in inner + outer) < -eps:
        raise RollException("The rolled sheet crosses the roll axis")
    return inner, outer


def _revolveProfile(inner, outer, sweep):
    pts = [Vector(r, 0.0, z) for r, z in inner + list(reversed(outer))]
    profile = Part.Face(Part.makePolygon(pts + [pts[0]]))
    return profile.revolve(Vector(), Vector(0, 0, 1), sweep)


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


def smCreateRollFromSketch(sketch, thickness=1.0, angle=360.0, gap=0.0,
                           reference="Inside", kfactor=0.5, reversed_=False):
    """Roll the profile of a sketch around its axis (contour roll).

    The roll starts at the sketch plane and turns around the axis by the
    rolled angle, less the seam gap.
    """
    if thickness <= eps:
        raise RollException("The thickness must be greater than zero")
    points, frame = sketchRollProfile(sketch)
    inner, outer = _profileFromPoints(points, thickness, reference)
    sweep = _sweepAngle(inner, outer, angle, gap, kfactor)
    shell = _revolveProfile(inner, outer, sweep)
    if reversed_:
        shell.rotate(Vector(), Vector(0, 0, 1), -sweep)
    shell.transformShape(frame.toMatrix(), True)
    return shell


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

    def placement(self):
        """Placement that brings the flat pattern tangent to the roll.

        The flat sheet touches the neutral surface at the middle of the
        face, with its material on the same side as the rolled sheet.
        """
        um, vm = self.umid, self.vmid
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


def unrollShape(shape, faceName, kfactorFunc):
    """Flat pattern of a rolled sheet metal shape.

    ``kfactorFunc(insideRadius, thickness)`` returns the ANSI K-factor.
    Returns (flat solid placed tangent to the roll, flat face at the
    origin for the sketch, thickness).
    """
    face = shape.getElement(faceName)
    thickness = rollThickness(shape, face)
    _loc, _axis, radius, sin_a, cos_a = _surfaceData(face.Surface)
    umin, umax, vmin, vmax = face.ParameterRange
    probe = _RollMapping(face, thickness, 0.0)
    # Smallest inside radius of the sheet, used for the K-factor lookup.
    radii = [radius + v * sin_a for v in (vmin, vmax)]
    inside = min(radii) + (0.0 if probe.isInside else -thickness * cos_a)
    kfactor = kfactorFunc(inside, thickness)
    flat, placement, direction = unrollFace(face, thickness, kfactor)
    solid = flat.translated(direction * (-kfactor * thickness)).extrude(direction * thickness)
    solid.Placement = placement.multiply(solid.Placement)
    bb = flat.BoundBox
    sketchFace = flat.translated(Vector(-bb.XMin, -bb.YMin, 0.0))
    return solid, sketchFace, thickness


def flatPatternEdges(face, tolerance=0.01):
    """Edges of a flat face as lines and arcs only, for sketches."""
    from SheetMetalNewUnfolder import Edge2DCleanup

    return Edge2DCleanup.eliminate_bsplines(face.Edges, tolerance)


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
        SheetMetalTools.smAddAngleProperty(obj, "Angle",
            translate("SMRoll", "Rolled angle, 360 for a closed roll", "Property"), 360.0)
        SheetMetalTools.smAddLengthProperty(obj, "Gap",
            translate("SMRoll", "Seam gap, measured on the neutral surface at the bottom",
                      "Property"), 1.0)
        SheetMetalTools.smAddFloatProperty(obj, "KFactor",
            translate("SMRoll", "K-factor (ANSI) used to place the seam gap", "Property"), 0.5)
        SheetMetalTools.smAddProperty(obj, "App::PropertyLink", "Sketch",
            translate("SMRoll", "Sketch with the roll profile (lines) and, optionally, a "
                      "construction line as roll axis. When set, it replaces the "
                      "type, diameters and height", "Property"))
        SheetMetalTools.smAddBoolProperty(obj, "Reversed",
            translate("SMRoll", "Roll the sketch profile the other way around the axis",
                      "Property"), False)

    def getElementMapVersion(self, _fp, ver, _prop, restored):
        if not restored:
            return smElementMapVersion + ver
        return None

    def onChanged(self, fp, prop):
        if prop not in ("RollType", "Sketch") or not hasattr(fp, "Reversed"):
            return
        fromSketch = fp.Sketch is not None
        for name in ("RollType", "Diameter", "Height"):
            fp.setEditorMode(name, 2 if fromSketch else 0)
        fp.setEditorMode("TopDiameter", 0 if fp.RollType == "Cone" and not fromSketch else 2)
        fp.setEditorMode("Reversed", 0 if fromSketch else 2)

    def execute(self, fp):
        self.addVerifyProperties(fp)
        if fp.Sketch is not None:
            fp.Shape = smCreateRollFromSketch(fp.Sketch,
                                              thickness=fp.Thickness.Value,
                                              angle=fp.Angle.Value,
                                              gap=fp.Gap.Value,
                                              reference=fp.DiameterReference,
                                              kfactor=fp.KFactor,
                                              reversed_=fp.Reversed)
            return
        fp.Shape = smCreateRoll(type_=fp.RollType,
                                thickness=fp.Thickness.Value,
                                diameter=fp.Diameter.Value,
                                topDiameter=fp.TopDiameter.Value,
                                height=fp.Height.Value,
                                angle=fp.Angle.Value,
                                gap=fp.Gap.Value,
                                reference=fp.DiameterReference,
                                kfactor=fp.KFactor)


###################################################################################################
# Gui code
###################################################################################################

if SheetMetalTools.isGuiLoaded():
    from PySide import QtCore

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
            SheetMetalTools.taskConnectEnum(obj, self.form.rollType, "RollType",
                                            self.typeChanged)
            SheetMetalTools.taskConnectEnum(obj, self.form.diameterReference,
                                            "DiameterReference")
            SheetMetalTools.taskConnectSpin(obj, self.form.thicknessSpin, "Thickness")
            SheetMetalTools.taskConnectSpin(obj, self.form.diameterSpin, "Diameter")
            SheetMetalTools.taskConnectSpin(obj, self.form.topDiameterSpin, "TopDiameter")
            SheetMetalTools.taskConnectSpin(obj, self.form.heightSpin, "Height")
            SheetMetalTools.taskConnectSpin(obj, self.form.angleSpin, "Angle")
            SheetMetalTools.taskConnectSpin(obj, self.form.gapSpin, "Gap")
            SheetMetalTools.taskConnectSpin(obj, self.form.kFactorSpin, "KFactor")
            SheetMetalTools.taskConnectCheck(obj, self.form.reversedCheck, "Reversed")
            self.form.sketchName.setText(obj.Sketch.Label if obj.Sketch is not None else "")
            self.typeChanged()

        def typeChanged(self, _value=None):
            fromSketch = self.obj.Sketch is not None
            isCone = self.form.rollType.currentIndex() == roll_types.index("Cone")
            for name in ("rollType", "diameterSpin", "heightSpin", "topDiameterSpin"):
                getattr(self.form, name).setVisible(not fromSketch)
            for name in ("rollTypeLabel", "diameterLabel", "heightLabel", "topDiameterLabel"):
                getattr(self.form, name).setVisible(not fromSketch)
            self.form.topDiameterSpin.setEnabled(isCone)
            self.form.topDiameterLabel.setEnabled(isCone)
            self.form.reversedCheck.setVisible(fromSketch)
            self.form.reversedLabel.setVisible(fromSketch)
            self.form.diameterReferenceLabel.setText(
                translate("SheetMetal", "Sketch line is") if fromSketch
                else translate("SheetMetal", "Diameters measured on"))

        def isAllowedAlterSelection(self):
            return True

        def isAllowedAlterView(self):
            return True

        def accept(self):
            return SheetMetalTools.taskAccept(self)

        def reject(self):
            return SheetMetalTools.taskReject(self)

    class SMRollCommandClass:
        """Create a rolled cylinder or cone."""

        def GetResources(self):
            return {
                "Pixmap": os.path.join(icons_path, "SheetMetal_Roll.svg"),
                "MenuText": translate("SheetMetal", "Rolled Sheet"),
                "Accel": "R, L",
                "ToolTip": translate(
                    "SheetMetal",
                    "Create a rolled sheet.\n"
                    "With a sketch selected, its lines are rolled around its first\n"
                    "construction line (or its vertical axis) like a contour roll.\n"
                    "Without a sketch, a cylinder or cone is created by size.\n"
                    "Select the inside or outside face and use Unfold\n"
                    "to get the K-factor based flat blank.",
                ),
            }

        def Activated(self):
            doc = FreeCAD.ActiveDocument
            sketch = None
            for sel in Gui.Selection.getSelection():
                if SheetMetalTools.smIsSketchObject(sel):
                    sketch = sel
                    break
            doc.openTransaction("Roll")
            activeBody = Gui.ActiveDocument.ActiveView.getActiveObject("pdbody")
            if activeBody is not None:
                obj = doc.addObject("PartDesign::FeaturePython", "Roll")
                activeBody.addObject(obj)
            else:
                obj = doc.addObject("Part::FeaturePython", "Roll")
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
            return FreeCAD.ActiveDocument is not None

    Gui.addCommand("SheetMetal_Roll", SMRollCommandClass())
