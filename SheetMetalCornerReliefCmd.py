########################################################################
#
#  SheetMetalCornerReliefCmd.py
#
#  Copyright 2020 Jaise James <jaisekjames at gmail dot com>
#
#  This program is free software; you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation; either version 2 of the License, or
#  (at your option) any later version.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with this program; if not, write to the Free Software
#  Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston,
#  MA 02110-1301, USA.
#
#
########################################################################

import logging
import contextlib
import math
import os

import FreeCAD
import Part

import SheetMetalTools

# Debug diagnostics; silent unless a handler is attached (the unit tests attach one).
_log = logging.getLogger("SheetMetal.CornerRelief")

# List of properties to be saved as defaults.
smCornerReliefDefaultVars = ["Size", "SizeRatio", ("kfactor", "defaultKFactor"),
                             ("Miter", "defaultCornerMiter"),
                             ("MiterGap", "defaultCornerMiterGap"),
                             ("Refine", "defaultCornerRefine")]

# Properties of drafts of the miter, no longer used.
_obsoleteProperties = ("ReplaceCorner", "OverlapSide", "OverlapRatio", "BothCorners")


# ---- Copies from SheetMetalBendSolid.py -------------------------------------------------------
#
# The functions from here to `bend_solid` are COPIES of those in SheetMetalBendSolid.py, changed for
# the corner relief: a `tolerance` option (exact lines and arcs, more precise curves, the cylinder's
# start line where the bend starts), and an edge that is only a part of its curve is wrapped as that
# part. They are kept here on purpose, so that the other users of SheetMetalBendSolid.py (Fold,
# Sketch On Sheet Metal) are not affected as long as there are no tests for those. Once there are,
# the changes can go back there and these copies can be removed.


def get_point_on_cylinder(zero_vert, point, radius, center, axis, zero_vert_normal):
    """Calculate a point on a cylinder's surface projected from
    a given point.

    Args:
        zero_vert: The reference vertex on the cylinder.
        point: The point of interest to project onto the cylinder.
        radius: The radius of the cylinder.
        center: The center point of the cylinder's base.
        axis: The axis along which the cylinder extends.
        zero_vert_normal: A normal vector to the plane defined
            by `zero_vert`.

    Returns:
        A point on the cylinder surface.

    """
    # Calculate distance from point to the plane defined by `zero_vert`
    # and its normal.
    distance = zero_vert.distanceToPlane(point, zero_vert_normal)
    # Project the point onto the plane to find its base projection.
    projected_point = point.projectToPlane(zero_vert, zero_vert_normal)
    # Calculate the angle for the cylindrical projection based on the
    # distance and radius.
    angle = distance / radius
    # Create a copy of the axis inverted for transformation, avoiding
    # mutation of the original axis.
    inverted_axis = axis * -1
    # Compute the vector from the center to the projected point.
    vector = projected_point - center
    # Rotate the vector around the axis by the calculated angle to find
    # its new position.
    rotated_vector = (vector * math.cos(angle)
                      + inverted_axis * inverted_axis.dot(vector) * (1 - math.cos(angle))
                      + vector.cross(inverted_axis) * math.sin(angle)
                      )
    # Calculate the final point on the cylinder by adding the rotated
    # vector to the center.
    final_point = center + rotated_vector
    return final_point


def wrap_bspline(bspline, radius, zero_vert, center, axis, zero_vert_normal):
    """Wraps a B-Spline curve onto the surface of a cylinder.

    Args:
        bspline: The B-Spline curve to wrap.
        radius: The radius of the cylinder.
        zero_vert: The reference vertex on the cylinder.
        center: The center point of the cylinder's base.
        axis: The axis along which the cylinder extends.
        zero_vert_normal: A normal vector to the plane defined
            by `zero_vert`.

    Returns:
        The wrapped B-Spline curve as a Part.Shape object.

    """
    poles = bspline.getPoles()
    new_poles = []

    for point in poles:
        wrapped_point = get_point_on_cylinder(zero_vert, point, radius, center, axis,
                                              zero_vert_normal)
        new_poles.append(wrapped_point)

    new_bspline = bspline
    new_bspline.buildFromPolesMultsKnots(
        new_poles,
        bspline.getMultiplicities(),
        bspline.getKnots(),
        bspline.isPeriodic(),
        bspline.Degree,
        bspline.getWeights(),
    )

    return new_bspline.toShape()


def _is_zero(value, tolerance):
    return value == 0.0 if tolerance == 0.0 else abs(value) <= tolerance


def _is_unit(value, tolerance):
    return value in [1.0, -1.0] if tolerance == 0.0 else abs(abs(value) - 1.0) <= tolerance


def wrap_face(face, radius, axis, normal, zero_vert, center, zero_vert_normal,
              tolerance=0.0):
    """Wraps a face onto the surface of a cylinder by wrapping
    its edges.

    Args:
        face: The face to wrap.
        radius: The radius of the cylinder.
        axis: The axis along which the cylinder extends.
        normal: The normal vector to the face.
        zero_vert: The reference vertex on the cylinder.
        center: The center point of the cylinder's base.
        zero_vert_normal: A normal vector to the plane defined
            by `zero_vert`.
        tolerance: For recognizing straight edges parallel or perpendicular
            to the axis, which are wrapped exactly (as lines or arcs). The
            default 0 requires exact float equality. Above 0, other edges are
            wrapped more precisely, too.

    Returns:
        A list of Part.Shape objects representing the wrapped edges of
        the face.

    """
    def wrap_points(e):
        # Through points on the cylinder: closer than wrapping the poles, which lie off it.
        points = [get_point_on_cylinder(zero_vert, point, radius, center, axis,
                                        zero_vert_normal)
                  for point in e.discretize(Number=50)]
        curve = Part.BSplineCurve()
        curve.interpolate(points)
        return curve.toShape()

    edges = []
    for e in face.Edges:
        if tolerance > 0 and not isinstance(e.Curve, Part.Line):
            edges.append(wrap_points(e))
        elif isinstance(e.Curve, (Part.Circle, Part.ArcOfCircle)):
            poles = e.discretize(Number=50)
            bspline = Part.BSplineCurve()
            bspline.interpolate(poles)
            edges.append(wrap_bspline(bspline, radius, zero_vert, center, axis, zero_vert_normal))
        elif isinstance(e.Curve, Part.BSplineCurve):
            curve = e.Curve
            if (abs(e.FirstParameter - curve.FirstParameter) > 1e-9
                    or abs(e.LastParameter - curve.LastParameter) > 1e-9):
                # The edge is only a part of its curve (trimmed by a boolean): wrap that part.
                poles = e.discretize(Number=50)
                curve = Part.BSplineCurve()
                curve.interpolate(poles)
            edges.append(wrap_bspline(curve, radius, zero_vert, center, axis, zero_vert_normal))
        elif isinstance(e.Curve, Part.Line):
            start_point = e.valueAt(e.FirstParameter)
            end_point = e.valueAt(e.LastParameter)
            line_normal = end_point - start_point
            mid_point = start_point + line_normal/2.0
            line_normal.normalize()

            if (_is_zero(line_normal.dot(axis), tolerance)
                    and _is_zero(abs(
                            start_point.distanceToPlane(center, normal)
                            - end_point.distanceToPlane(center, normal)
                            ), tolerance)
            ):
                # Handling for specific geometric conditions.
                point1 = get_point_on_cylinder(zero_vert, start_point, radius, center, axis,
                                               zero_vert_normal)
                point2 = get_point_on_cylinder(zero_vert, mid_point, radius, center, axis,
                                               zero_vert_normal)
                point3 = get_point_on_cylinder(zero_vert, end_point, radius, center, axis,
                                               zero_vert_normal)
                arc = Part.Arc(point1, point2, point3)
                edges.append(arc.toShape())
            elif _is_unit(line_normal.dot(axis), tolerance):
                # Direct line along the axis.
                point1 = get_point_on_cylinder(zero_vert, start_point, radius, center, axis,
                                               zero_vert_normal)
                point2 = get_point_on_cylinder(zero_vert, end_point, radius, center, axis,
                                               zero_vert_normal)
                edges.append(Part.makeLine(point1, point2))
            elif _is_unit(line_normal.dot(normal), tolerance):
                # Direct line along the normal.
                point1 = get_point_on_cylinder(zero_vert, start_point, radius, center, axis,
                                               zero_vert_normal)
                point2 = get_point_on_cylinder(zero_vert, end_point, radius, center, axis,
                                               zero_vert_normal)
                edges.append(Part.makeLine(point1, point2))
            elif tolerance > 0:
                edges.append(wrap_points(e))
            else:
                # Generic case for any other line type.
                poles = e.discretize(Number=50)
                bspline = Part.BSplineCurve()
                bspline.interpolate(poles, PeriodicFlag=False)
                edges.append(
                    wrap_bspline(bspline, radius, zero_vert, center, axis, zero_vert_normal))
    return edges


def bend_solid(sel_face, sel_edge, bend_r, thickness, neutral_radius, axis, flipped,
               tolerance=0.0):
    """Bends a solid along a specified axis and radius.

    Args:
        sel_face: The selected face to bend.
        sel_edge: The selected edge to define the bending start point.
        bend_r: The radius of bending.
        thickness: Thickness of the solid.
        neutral_radius: The neutral radius of bending.
        axis: The axis along which to bend.
        flipped: Boolean indicating if the bend is inverted.
        tolerance: Passed to `wrap_face`.

    Returns:
        A Part.Shape object representing the bent solid.

    """
    normal = sel_face.normalAt(0, 0)
    zero_vert = sel_edge.Vertexes[0].Point

    if not flipped:
        center = zero_vert + normal*bend_r
        zero_vert_normal = normal.cross(axis) * -1
        shape = Part.makeCylinder(bend_r, 100, center, axis, 360)
    else:
        center = zero_vert - normal*(bend_r+thickness)
        zero_vert_normal = normal.cross(axis)
        shape = Part.makeCylinder(bend_r + thickness, 100, center, axis, 360)

    if tolerance > 0:
        # The cylinder's start line where the bend starts, as on FreeCAD's own bends. In other
        # places OCC's UnifySameDomain can run forever when it merges the bend with the rest
        # of the bend it continues.
        far = max((vertex.Point for vertex in sel_face.Vertexes),
                  key=lambda point: abs(point.distanceToPlane(zero_vert, zero_vert_normal)))
        far = get_point_on_cylinder(zero_vert, far, neutral_radius, center, axis,
                                    zero_vert_normal)
        first, last = [shape.Face1.Surface.parameter(point)[0] for point in (zero_vert, far)]
        turn = (last - first + math.pi) % (2.0 * math.pi) - math.pi
        shape.rotate(center, axis, math.degrees(first if turn > 0 else last))
    face_elt = shape.Face1
    outWire = sel_face.OuterWire
    # Part.show(outWire, "outWire")
    wrap_wire = wrap_face(outWire, neutral_radius, axis, normal, zero_vert, center,
                          zero_vert_normal, tolerance)
    edge_list = Part.__sortEdges__(wrap_wire)
    wire = Part.Wire(edge_list)
    # Part.show(myWire, "myWire")
    OuterFace = Part.Face(face_elt.Surface, wire)
    # f.check(True)
    OuterFace.validate()
    if tolerance > 0:
        # The precise curves get edges with hardly any tolerance, which the check rejects.
        OuterFace.limitTolerance(1e-5)
        OuterFace = _tolerant(OuterFace)
    # Part.show(OuterFace, "OuterFace")
    OuterFace.check(True)  # No output = good.
    # Part.show(OuterFace, "OuterFace")
    for fWire in sel_face.Wires:
        if not outWire.isEqual(fWire):
            wrap_wire = wrap_face(fWire, neutral_radius, axis, normal, zero_vert, center,
                                  zero_vert_normal, tolerance)
            edge_list = Part.__sortEdges__(wrap_wire)
            wire = Part.Wire(edge_list)
            # Part.show(myWire, "myWire")
            InnerFace = Part.Face(face_elt.Surface, wire)
            # f.check(True)
            InnerFace.validate()
            if tolerance > 0:
                InnerFace.limitTolerance(1e-5)
                InnerFace = _tolerant(InnerFace)
            # Part.show(InnerFace, "InnerFace")
            InnerFace.check(True)  # No output = good
            # Part.show(InnerFace, "InnerFace")
            OuterFace = OuterFace.cut(InnerFace)

    if not flipped:
        bent_solid = OuterFace.makeOffsetShape(thickness, 0.0, fill=True)
    else:
        bent_solid = OuterFace.makeOffsetShape(-thickness, 0.0, fill=True)
    # Part.show(bendsolid, "bendsolid")
    return bent_solid


# ---- End of the copies from SheetMetalBendSolid.py ---------------------------------------------


def bendAngle(theFace, edge_vec):
    # Start to investigate the angles
    # at self.__Shape.Faces[face_idx].ParameterRange[0].
    # Part.show(theFace,"theFace")
    # valuelist =  theFace.ParameterRange
    # print(valuelist)
    angle_0 = theFace.ParameterRange[0]
    angle_1 = theFace.ParameterRange[1]

    # idea: identify the angle at edge_vec = P_edge.Vertexes[0].copy().Point
    # This will be = angle_start
    # calculate the tan_vec from valueAt
    edgeAngle, edgePar = theFace.Surface.parameter(edge_vec)
    # print("the angles: ", angle_0, " ", angle_1, " ", edgeAngle, " ", edgeAngle - 2*math.pi)
    if SheetMetalTools.smIsEqualAngle(angle_0, edgeAngle):
        angle_start = angle_0
        angle_end = angle_1
    else:
        angle_start = angle_1
        angle_end = angle_0
    bend_angle = angle_end - angle_start
    # # Need to have the angle_tan before correcting the sign.
    # angle_tan = angle_start + bend_angle/6.0
    if bend_angle < 0.0:
        bend_angle = -bend_angle
    # print(math.degrees(bend_angle))
    return math.degrees(bend_angle)


def closest_edge(
        shape,
        source_edge,
        point,
        tolerance=1e-4,
        angle_tolerance_deg=5.0):
    """Flange part reaching past the corner, next to the bend of `source_edge`.

    `source_edge` is a bend edge on the flat face and `point` the corner point. Returns a
    straight edge along the flange start line, from the end of the bend at the corner to
    where the flange ends past the corner (its length is the weld width), or None if the
    flange does not reach past the corner.

    Found through the edges meeting at the bend end, so faces split by extra edges (e.g.
    from a mitered corner or an imported file) do not matter; collinear pieces are joined.
    """
    point = FreeCAD.Vector(point)

    def unit_dir(edge):
        start, end = edge.Vertexes[0].Point, edge.Vertexes[-1].Point
        direction = end - start
        return direction.normalize() if direction.Length > tolerance else None

    def far_vertex(edge, vertex):
        for candidate in edge.Vertexes:
            if not candidate.Point.isEqual(vertex.Point, tolerance):
                return candidate
        return None

    def at_point(vertex):
        return vertex.Point.isEqual(point, tolerance)

    def fmt(position):
        return "(%.4f, %.4f, %.4f)" % (position.x, position.y, position.z)

    def describe(edges):
        return [(type(edge.Curve).__name__, fmt(edge.Vertexes[0].Point),
                 fmt(edge.Vertexes[-1].Point)) for edge in edges]

    _log.debug("closest_edge: source %s-%s, corner %s",
               fmt(source_edge.Vertexes[0].Point), fmt(source_edge.Vertexes[-1].Point),
               fmt(point))
    src_dir = unit_dir(source_edge)
    if src_dir is None:
        _log.debug("closest_edge: degenerate source edge")
        return None
    # Direction along the bend pointing past the corner.
    far_src = max((vertex.Point for vertex in source_edge.Vertexes),
                  key=lambda position: (position - point).Length)
    past = point - far_src
    if past.Length < tolerance:
        return None
    past.normalize()
    direction_limit = math.cos(math.radians(angle_tolerance_deg))

    faces = shape.ancestorsOfType(source_edge, Part.Face)
    cylfaces = [face for face in faces if isinstance(face.Surface, Part.Cylinder)]
    _log.debug("closest_edge: faces at source edge: %s",
               [type(face.Surface).__name__ for face in faces])
    if not cylfaces:
        return None
    # The bend's arc at the corner, and its other end: where the flange starts. The arc
    # may be split by extra vertices (e.g. left over from an old weld): follow it.
    start = None
    arc = None
    for edge in cylfaces[0].Edges:
        if edge.isSame(source_edge) or not isinstance(edge.Curve, Part.Circle):
            continue
        corner_vertices = [vertex for vertex in edge.Vertexes if at_point(vertex)]
        if corner_vertices:
            arc = edge
            start = far_vertex(edge, corner_vertices[0])
            break
    walked = [arc] if arc is not None else []
    while start is not None:
        next_arc = None
        for edge in shape.ancestorsOfType(start, Part.Edge):
            same_circle = (
                isinstance(edge.Curve, Part.Circle)
                and abs(edge.Curve.Radius - arc.Curve.Radius) <= tolerance
                and (edge.Curve.Center - arc.Curve.Center).cross(arc.Curve.Axis).Length
                <= tolerance)
            if same_circle and not any(edge.isSame(done) for done in walked):
                next_arc = edge
                break
        if next_arc is None:
            break
        walked.append(next_arc)
        start = far_vertex(next_arc, start)
    if start is None:
        _log.debug("closest_edge: no bend arc at the corner; bend face edges: %s",
                   describe(cylfaces[0].Edges))
        return None
    _log.debug("closest_edge: bend arc in %d piece(s); flange starts at %s; edges there: %s",
               len(walked), fmt(start.Point), describe(shape.ancestorsOfType(start, Part.Edge)))

    # Outward normal of the flange's surface on this side: the bend's where they meet.
    normal = cylfaces[0].normalAt(*cylfaces[0].Surface.parameter(start.Point))

    def on_flange(edge):
        """Whether `edge` bounds the flange's own surface. Where the two flanges touch (miter
        without a gap) the other one's end carries the line on, but faces the other way."""
        for face in shape.ancestorsOfType(edge, Part.Face):
            if (isinstance(face.Surface, Part.Plane)
                    and face.normalAt(0, 0).dot(normal) > direction_limit):
                return True
        return False

    def next_piece(vertex, exclude):
        """Straight edge of the flange at `vertex` running past the corner along the bend."""
        for edge in shape.ancestorsOfType(vertex, Part.Edge):
            if (any(edge.isSame(done) for done in exclude)
                    or not isinstance(edge.Curve, Part.Line)):
                continue
            direction = unit_dir(edge)
            if direction is None or abs(direction.dot(src_dir)) < direction_limit:
                continue
            other = far_vertex(edge, vertex)
            if (other is not None and (other.Point - vertex.Point).dot(past) > tolerance
                    and on_flange(edge)):
                return edge, other
        return None

    pieces = []
    vertex = start
    found = next_piece(vertex, pieces)
    while found is not None:
        edge, vertex = found
        pieces.append(edge)
        found = next_piece(vertex, pieces)
    if not pieces:
        _log.debug("closest_edge: flange does not reach past the corner")
        return None
    _log.debug("closest_edge: flange reaches past the corner to %s (%d pieces)",
               fmt(vertex.Point), len(pieces))
    return Part.makeLine(start.Point, vertex.Point)


###################################################################################################
# Corner relief and miter
#
# The corner is described by the two straight bend edges the user selected on one flat face
# of the sheet (SMCorner). Each "leg" is a bend with its flange. Far enough from the corner
# every leg has a constant cross section.
# Miter (build): the miter replaces everything near the corner: each leg's clean cross
# section (bend and flange) is extruded along its bend line towards the corner, the flanges
# cut square to the sheet where they meet (gap and overlap), the bends ending at the corner
# point, and the flat face is filled up to the corner.
# Relief (cutRelief, weld): drawn in the flat pattern and cut from the flat face, wrapped
# onto the bends and moved onto the flanges, into the mitered corner or into the corner as
# it is (Miter off).
###################################################################################################

_CORNER_TOL = 1e-4        # Geometric tolerance [mm].
_CORNER_AREA_RTOL = 1e-5  # Relative tolerance when comparing leg cross section areas.

# Debug: show the intermediate shapes of the miter as "CornerDebug_*" objects in
# the active document. Every recompute adds a new set, so delete them between runs and set
# this back to False when done.
CORNER_DEBUG_SHOW = False


# Alternative receiver for the debug shapes: callable(shape, name). The unit tests set it
# to collect them into the FreeCAD files they save for failed tests.
_debugSink = None


def _debugEnabled():
    return CORNER_DEBUG_SHOW or _debugSink is not None


def _debugShow(shape, name):
    if shape is None or shape.isNull():
        return
    if _debugSink is not None:
        _debugSink(shape, name)
    elif CORNER_DEBUG_SHOW:
        Part.show(shape, "CornerDebug_" + name)


def _cornerError(msg):
    return SheetMetalTools.SMException(FreeCAD.Qt.translate("SheetMetal", msg))


def _unit(vec):
    vec = FreeCAD.Vector(vec)
    if vec.Length < 1e-12:
        raise _cornerError("Degenerate corner geometry")
    return vec.normalize()


def _polygonFace(points):
    return Part.Face(Part.makePolygon(list(points) + [points[0]]))


def _halfSpace(origin, normal, size):
    """Large box holding the points p with (p - origin) . normal <= 0."""
    normal = _unit(normal)
    if abs(normal.x) < 0.9:
        inPlane1 = _unit(normal.cross(FreeCAD.Vector(1, 0, 0)))
    else:
        inPlane1 = _unit(normal.cross(FreeCAD.Vector(0, 1, 0)))
    inPlane2 = normal.cross(inPlane1)
    corners = [origin + inPlane1 * sign1 * size + inPlane2 * sign2 * size
               for sign1, sign2 in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
    return _polygonFace(corners).extrude(normal * -size)


def _slabBox(point, normal, thickness, size):
    """Box holding a flat piece of sheet: from `point` on, `thickness` along `normal`."""
    margin = normal * (thickness * 1e-3)
    return _halfSpace(point + normal * thickness + margin, normal, size).common(
        _halfSpace(point - margin, -normal, size))


def _outline(shape, samples=16):
    """Points along all edges of `shape` (vertices and points along curves): for extents
    in a direction, tighter than the bounding box on slanted shapes."""
    return [point for edge in shape.Edges for point in edge.discretize(samples)]


def _removeSplitter(shape):
    """shape.removeSplitter(), or `shape` itself if that fails or breaks it (it can, e.g.
    where two legs touch along a line only, or on welded corners). Works on a copy:
    removeSplitter can change its input in place."""
    volume = shape.Volume
    copied = shape.copy()
    try:
        merged = copied.removeSplitter()
    except Part.OCCError:
        return _unified(shape)
    if not merged.isValid() or abs(merged.Volume - volume) > 1e-6 * max(abs(volume), 1.0):
        return _unified(shape)
    # isValid misses some damage (e.g. edges no longer lying on their merged faces, on a
    # welded corner), which makes later booleans fail without an error. Imported parts may
    # have such flaws already: only damage done by the merge counts. So only the faces
    # the merge made are checked (the others are the input's own: compared with the copy
    # it merged, as copying gives every face a new identity); if they fail, the whole
    # shapes are compared.
    old = {}
    for face in copied.Faces:
        old.setdefault(face.hashCode(), []).append(face)
    made = [face for face in merged.Faces
            if not any(face.isSame(other) for other in old.get(face.hashCode(), []))]
    if not made or _checked(Part.makeCompound(made)):
        return _unified(merged)
    # Mostly edges a little off their merged faces: the smallest tolerance (of the merged
    # faces only) that covers it. No more than 1e-4 mm: later booleans take anything closer
    # than the tolerance as touching.
    for tolerance in (1e-5, 1e-4):
        for face in made:
            face.limitTolerance(tolerance)      # At least that; the faces are shared.
        if _checked(Part.makeCompound(made)) and merged.isValid():
            return _unified(merged)
    if not _checked(merged) and _checked(shape):
        return _unified(shape)
    return merged


def _withoutLooseEdges(shape):
    """`shape` without edges that lie loose within a face: a fuse leaves one where the edge of
    one piece only touches the face of another (two bends with a weld tab along their seam),
    and merging such a face breaks it."""
    loose = [wire for face in shape.Faces for wire in face.Wires
             if wire.Edges and all(edge.Orientation == "Internal" for edge in wire.Edges)]
    if not loose:
        return shape
    result = shape.removeShape(loose)
    if (not result.isValid() or len(result.Solids) != len(shape.Solids)
            or abs(result.Volume - shape.Volume) > 1e-6 * max(abs(shape.Volume), 1.0)):
        return shape
    # Where two walls touch along a line only, those edges hold that contact: without them the
    # shape intersects itself.
    if not _checked(result) and _checked(shape):
        return shape
    return result


def _splitLeft(shape):
    """Whether two faces of `shape` that share an edge lie on the same plane or cylinder."""
    def same(first, second):
        if type(first) is not type(second) or not isinstance(first, (Part.Plane, Part.Cylinder)):
            return False
        if first.Axis.cross(second.Axis).Length > 1e-6:
            return False
        if isinstance(first, Part.Plane):
            return abs((second.Position - first.Position).dot(first.Axis)) < _CORNER_TOL
        return (abs(first.Radius - second.Radius) < _CORNER_TOL
                and (second.Center - first.Center).cross(first.Axis).Length < _CORNER_TOL)
    owners = {}
    for face in shape.Faces:
        surface = face.Surface
        for edge in face.Edges:
            around = owners.setdefault(edge.hashCode(), [])
            if any(edge.isSame(other) and not face.isSame(otherFace)
                   and same(surface, otherSurface)
                   for other, otherFace, otherSurface in around):
                return True
            around.append((edge, face, surface))
    return False


def _unified(shape):
    """`shape` with the faces merged that removeSplitter left split (it gives up on some
    bends without an error) or could not merge without damage (walls that touch along a
    line only); `shape` itself if there are none, or if that breaks it."""
    if not _splitLeft(shape):
        return shape        # UnifySameDomain can run forever, also with nothing to merge.
    try:
        unify = Part.ShapeUpgrade.UnifySameDomain(shape.copy(), True, True, False)
        unify.build()
        unified = unify.shape()
    except (AttributeError, TypeError, RuntimeError, Part.OCCError):
        return shape        # Not in older FreeCAD versions.
    if (unified.isNull() or len(unified.Faces) >= len(shape.Faces) or not unified.isValid()
            or abs(unified.Volume - shape.Volume) > 1e-6 * max(abs(shape.Volume), 1.0)):
        return shape
    if _checked(unified):
        return unified
    # Edges a little off their merged faces, as in `_removeSplitter`.
    old = [face.Area for face in shape.Faces]
    made = [face for face in unified.Faces
            if min(abs(face.Area - area) for area in old) > 1e-9 * max(face.Area, 1.0)]
    for tolerance in (1e-5, 1e-4):
        for face in made:
            face.limitTolerance(tolerance)
        if _checked(unified) and unified.isValid():
            return unified
    return shape


def _checked(shape):
    """Whether `shape` passes the boolean operations check (stricter than isValid)."""
    try:
        shape.check(True)
    except Exception:  # check raises a plain error listing what it found
        return False
    return True


def _tolerant(shape):
    """`shape` (just bent or cut) with its tolerance raised if edges lie a little off their
    faces: the smallest that covers it, no more than 1e-4 mm (`_removeSplitter`)."""
    for tolerance in (1e-5, 1e-4):
        if _checked(shape):
            break
        shape = shape.copy()
        shape.limitTolerance(tolerance)     # At least that.
    return shape


def _straightRun(points):
    """The longest run of neighbouring points (None: missing) on one straight line, at least
    three: (first point, vector to the last one), or None."""
    best = None
    for first in range(len(points) - 2):
        start, second = points[first:first + 2]
        if start is None or second is None or (second - start).Length < _CORNER_TOL:
            continue
        direction = _unit(second - start)
        last = first + 1
        while (last + 1 < len(points) and points[last + 1] is not None
               and (points[last + 1] - start).cross(direction).Length < _CORNER_TOL * 10):
            last += 1
        if last > first + 1 and (best is None or last - first > best[1] - best[0]):
            best = first, last
    return None if best is None else (points[best[0]], points[best[1]] - points[best[0]])


def _frame(origin, xDir, yDir, zDir):
    """Matrix from local coordinates (x, y, z) to the frame at `origin` with these axes."""
    return FreeCAD.Matrix(xDir.x, yDir.x, zDir.x, origin.x,
                          xDir.y, yDir.y, zDir.y, origin.y,
                          xDir.z, yDir.z, zDir.z, origin.z,
                          0, 0, 0, 1)


class _CornerLeg:
    """One bend (with its flange) meeting at the corner."""

    def __init__(self, edge, flatFace, cylFace):
        self.edge = edge
        self.flat = flatFace      # Flat face of the sheet next to the bend edge.
        self.cyl = cylFace        # Bend face next to the bend edge (None: a side edge).
        start = edge.Vertexes[0].Point
        end = edge.Vertexes[-1].Point
        if (end - start).Length < _CORNER_TOL:
            raise _cornerError("Selected edge is too short")
        self.linePoint = start
        self.lineDir = _unit(end - start)
        if not isinstance(edge.Curve, Part.Line):
            # Imported geometry sometimes stores straight edges as B-splines.
            for sample in edge.discretize(7):
                if (sample - start).cross(self.lineDir).Length > _CORNER_TOL * 10:
                    raise _cornerError("Selected edges must be straight bend edges")
        self.alongBend = None     # Along the bend line, pointing past the corner.
        self.towardBend = None    # In the flat face, perpendicular to alongBend, towards
        #                           the bend.
        self.normal = None        # Of the flat face, out of the material.
        self.far = 0.0          # Distance from the corner to the far end of the bend.
        self.clean = None       # Distance from the corner of the clean cross section.
        self.profile = None     # Clean cross section (bend + flange).
        self.slope = None       # Sloping free edge of the last flat segment (`_findSlope`).
        self.step = None        # What a step takes from the rebuilt leg (`_dropStep`).
        self.isClean = None     # Whether the section at a distance is undamaged.
        # Flange after the bend (SMCorner._flange) and where it meets the other flange
        # (SMCorner._seam).
        self.flangeNormal = None
        self.tangent = None
        self.flangeDir = None
        self.flangeMid = None
        self.seamAway = None
        self.seamOut = None
        self.seamInner = None
        self.innerRadius = None   # Bend radius on the inner surface.
        self.bendAngle = None     # Radians.
        self.selectedOuter = None  # The selected flat face continues on the bend's outer
        #                            surface.


class SMCorner:
    """Corner of a sheet metal part, defined by two bend edges on the same flat face, or
    by one bend edge and a plain side edge of that face (`single`: the end of a single
    bend, as on an L profile; only reliefs, no miter or weld).

    `build()` returns the shape with the corner mitered: both legs continued up to the
    miter plane, meeting there without a gap, closing the corner.
    """

    def __init__(self, shape, edge1, edge2, allowTilted=False, refine=True):
        """`allowTilted`: the two flat faces may lie in different planes (the upper corner of
        a hat or box whose rims slope), as long as the bend lines meet. `refine`: merge the
        split faces of the results (`_refined`)."""
        self.refine = refine
        # Only work on the solid that owns the edges; other bodies are passed through.
        owner = [solid for solid in shape.Solids
                 if any(candidate.isSame(edge1) for candidate in solid.Edges)
                 and any(candidate.isSame(edge2) for candidate in solid.Edges)]
        if not owner:
            raise _cornerError("Both selected edges must belong to the same solid")
        self.others = [solid for solid in shape.Solids if not solid.isSame(owner[0])]
        # Work on a copy: booleans may raise the tolerances of their input in place, which
        # changes the result of the next corner built on the same shape.
        indices = [next(index for index, candidate in enumerate(owner[0].Edges)
                        if candidate.isSame(edge)) for edge in (edge1, edge2)]
        self.shape = owner[0].copy()
        edge1, edge2 = [self.shape.Edges[index] for index in indices]
        self.size = self.shape.BoundBox.DiagonalLength * 2.0 + 10.0

        self.legs = []
        for edge in (edge1, edge2):
            faces = self.shape.ancestorsOfType(edge, Part.Face)
            flats = [face for face in faces if isinstance(face.Surface, Part.Plane)]
            cyls = [face for face in faces if isinstance(face.Surface, Part.Cylinder)]
            if not flats:
                raise _cornerError("Each selected edge must lie on a flat face")
            self.legs.append(_CornerLeg(edge, flats[0], cyls[0] if cyls else None))
            self.legs[-1].flats = flats
        # The bend first, the side edge (without a bend) second.
        self.legs.sort(key=lambda leg: leg.cyl is None)
        leg1, leg2 = self.legs
        if leg1.cyl is None:
            raise _cornerError("At least one selected edge must lie between a flat face and "
                               "a bend face")
        self.single = leg2.cyl is None
        if self.single:
            # Of the faces at the side edge, the one the bend starts from.
            normal = self._flatNormal(leg1)
            leg2.flat = max(leg2.flats, key=lambda face: _unit(face.normalAt(
                *face.Surface.parameter(leg2.edge.CenterOfMass))).dot(normal))

        for leg in self.legs:
            leg.normal = self._flatNormal(leg)
        self.faceNormal = leg1.normal   # Points out of the material (see `_inPlane`).
        self.tilted = leg1.normal.dot(leg2.normal) < 1 - 1e-6
        if (self.tilted and (self.single or not allowTilted)
                or not self.tilted and abs((leg2.linePoint - leg1.linePoint).dot(
                    self.faceNormal)) > _CORNER_TOL * 10):
            raise _cornerError("Both selected edges must lie on the same flat face of the sheet")
        self.cornerPoint = self._cornerPoint()
        for leg in self.legs:
            farPoint = max((vertex.Point for vertex in leg.edge.Vertexes),
                           key=lambda position: (position - self.cornerPoint).Length)
            towards = self.cornerPoint - farPoint
            leg.alongBend = _unit(leg.lineDir * (1 if leg.lineDir.dot(towards) > 0 else -1))
            leg.towardBend = self._outward(leg)
        self._view = None
        self._miterNormal = _unit(leg1.alongBend - leg2.alongBend)
        # Outside corner: each bend lies towards where the other bend line continues
        # past the corner. Inside corner (a notch in the flat face): both bends lie in the
        # notch, away from where the other bend line continues.
        towards1 = leg1.towardBend.dot(leg2.alongBend)
        towards2 = leg2.towardBend.dot(leg1.alongBend)
        if towards1 > 1e-6 and towards2 > 1e-6:
            self.inside = False
        elif towards1 < -1e-6 and towards2 < -1e-6:
            self.inside = True
        else:
            raise _cornerError("The selected edges do not form a corner")
        self.thk = self._thickness()
        for leg in self.legs:
            if leg.cyl is not None:
                leg.far = self._legExtent(leg)
        # The corner as it is (Miter off) until `build` miters it.
        self.mitered = False
        # Upper corner (`weldRims`): where each rim starts on its bend line.
        self.rimStarts = None
        self._reaches = None, {}    # `_insideReach`: the shape measured, what was found.
        self.gap = 0.0
        self.overlap = "None"
        # Both bends carried on until they meet at the miter plane (`buildRelieved`).
        self.closed = False
        self.closedUpper = False    # The same for a hat's or box's upper bends.
        self.wallEnds, self.cover = [None, None], None      # `rimHole`.
        self.holeOnly = [False, False]      # `_findHoleOnly`.
        # The rims that `separate` ended: start, normal, direction, where they end, full width.
        self.rims = []
        self.rimTools = []          # What the relief takes from the rims (`rejoin`).
        self.ofMiter = False        # `gap` and `overlap` are those of the part (`upperCorner`).

    # ---- Analysis ------------------------------------------------------------------------

    def _refined(self, shape):
        """A result with its split faces merged, or as it is with `refine` off."""
        return _removeSplitter(_withoutLooseEdges(shape)) if self.refine else shape

    @staticmethod
    def _flatNormal(leg):
        mid = leg.edge.CenterOfMass
        return _unit(leg.flat.normalAt(*leg.flat.Surface.parameter(mid)))

    @contextlib.contextmanager
    def _inPlane(self, index):
        """The flat pattern as seen from leg `index`. Rims in one plane: nothing to do.
        `tilted`: each leg has its own flat pattern, in its own flat face's plane, where the
        other leg is its mirror image across the line in which that plane and the miter
        plane meet. Inside this context `faceNormal` and the other leg's directions are
        those; what is about both legs in space (`limitPlane`, `endPlane`) belongs
        outside it."""
        if not self.tilted:
            yield
            return
        leg, other = self.legs[index], self.legs[1 - index]
        self._view = index
        saved = self.faceNormal, other.alongBend, other.towardBend
        line = _unit(leg.normal.cross(self._miterNormal))

        def mirrored(direction):
            return line * (2.0 * direction.dot(line)) - direction

        self.faceNormal = leg.normal
        other.alongBend = mirrored(leg.alongBend)
        other.towardBend = mirrored(leg.towardBend)
        try:
            yield
        finally:
            self.faceNormal, other.alongBend, other.towardBend = saved
            self._view = None

    def _cornerPoint(self):
        """Intersection of the two bend lines."""
        leg1, leg2 = self.legs
        offset = leg1.linePoint - leg2.linePoint
        cosAngle = leg1.lineDir.dot(leg2.lineDir)
        along1 = leg1.lineDir.dot(offset)
        along2 = leg2.lineDir.dot(offset)
        denominator = 1.0 - cosAngle * cosAngle
        if abs(denominator) < 1e-9:
            raise _cornerError("Selected edges are parallel")
        closest1 = leg1.linePoint + leg1.lineDir * ((cosAngle * along2 - along1) / denominator)
        closest2 = leg2.linePoint + leg2.lineDir * ((along2 - cosAngle * along1) / denominator)
        if (closest1 - closest2).Length > _CORNER_TOL * 10:
            raise _cornerError("Selected edges do not meet at a corner")
        return (closest1 + closest2) * 0.5

    def _outward(self, leg):
        candidate = _unit(leg.normal.cross(leg.alongBend))
        step = min(0.05, leg.edge.Length * 0.01)
        middle = leg.edge.CenterOfMass
        for sign in (1, -1):
            if leg.flat.isInside(middle - candidate * (sign * step), _CORNER_TOL, True):
                return candidate * sign
        raise _cornerError("Could not find the flat side of a selected edge")

    def _thickness(self):
        leg = self.legs[0]
        probe = leg.edge.CenterOfMass - leg.towardBend * min(0.05, leg.edge.Length * 0.01)
        ray = Part.makeLine(probe + self.faceNormal * _CORNER_TOL,
                            probe - self.faceNormal * self.size)
        for segment in self.shape.common(ray).Edges:
            startsAtProbe = min((vertex.Point - probe).Length for vertex in segment.Vertexes)
            if startsAtProbe < _CORNER_TOL * 100:
                return segment.Length
        raise _cornerError("Could not measure the sheet thickness")

    def _legExtent(self, leg):
        """Distance from the corner to the far end of the bend (all coaxial bend faces)."""
        bendSurface = leg.cyl.Surface
        far = max((vertex.Point - self.cornerPoint).dot(-leg.alongBend)
                  for vertex in leg.edge.Vertexes)
        for face in self.shape.Faces:
            surface = face.Surface
            if not isinstance(surface, Part.Cylinder):
                continue
            if abs(abs(surface.Axis.dot(bendSurface.Axis)) - 1) > 1e-6:
                continue
            offAxis = (surface.Center - bendSurface.Center).cross(bendSurface.Axis).Length
            if offAxis > _CORNER_TOL * 10:
                continue
            for vertex in face.Vertexes:
                far = max(far, (vertex.Point - self.cornerPoint).dot(-leg.alongBend))
        return far

    # ---- Leg cross sections --------------------------------------------------------------

    def _legShape(self, leg):
        """The part without the flat sheet on the far side of the bend line of `leg`
        (what `_section` crops from every section): cut once per leg, as the cropped
        region is the same prism all along the bend."""
        cropped = getattr(leg, "cropped", None)
        if cropped is None:
            big = self.size
            slack = self.thk * 0.01
            below = leg.normal * (self.thk + slack)
            start = self.cornerPoint + leg.alongBend * big
            crop = _polygonFace([start + leg.normal * slack,
                                 start - leg.towardBend * big + leg.normal * slack,
                                 start - leg.towardBend * big - below,
                                 start - below]).extrude(-leg.alongBend * 2 * big)
            try:
                cropped = self.shape.cut(crop)
            except Part.OCCError:
                cropped = False
            if cropped is not False and not cropped.Solids:
                cropped = False
            leg.cropped = cropped
        return cropped

    def _section(self, leg, dist):
        """Cross section of the bend + flange of `leg` at `dist` from the corner.

        Fast path: the plane's section edges of the cropped part (`_legShape`), closed
        into faces. Falls back to the boolean of the part with the plane if those edges do
        not close."""
        sectionPoint = self.cornerPoint - leg.alongBend * dist
        cropped = self._legShape(leg)
        if cropped:
            try:
                edges = cropped.section(Part.Plane(sectionPoint, leg.alongBend).toShape()).Edges
                wires = [Part.Wire(group) for group in Part.sortEdges(edges)] if edges else []
            except (Part.OCCError, ValueError):
                wires = None
            if wires is not None and all(wire.isClosed() for wire in wires):
                vertex = Part.Vertex(sectionPoint)
                faces = []
                for wire in wires:
                    face = Part.Face(wire)
                    if face.isValid() and face.distToShape(vertex)[0] < self.thk * 0.01:
                        faces.append(face)
                if not faces:
                    return None
                return faces[0] if len(faces) == 1 else Part.makeCompound(faces)
        return self._sectionBoolean(leg, dist)

    def _sectionBoolean(self, leg, dist):
        """`_section` by the boolean of the part with the plane (the original way)."""
        big = self.size
        sectionPoint = self.cornerPoint - leg.alongBend * dist
        plane = _polygonFace([sectionPoint + leg.towardBend * signAcross * big
                              + leg.normal * signNormal * big
                              for signAcross, signNormal in ((-1, -1), (1, -1), (1, 1), (-1, 1))])
        section = self.shape.common(plane)
        if not section.Faces:
            return None
        # Remove the flat part of the sheet from the section.
        slack = self.thk * 0.01
        below = leg.normal * (self.thk + slack)
        crop = _polygonFace([sectionPoint + leg.normal * slack,
                             sectionPoint - leg.towardBend * big + leg.normal * slack,
                             sectionPoint - leg.towardBend * big - below,
                             sectionPoint - below])
        rest = section.cut(crop)
        vertex = Part.Vertex(sectionPoint)
        faces = [face for face in rest.Faces if face.distToShape(vertex)[0] < self.thk * 0.01]
        if not faces:
            return None
        return faces[0] if len(faces) == 1 else Part.makeCompound(faces)

    def _sectionArea(self, leg, dist):
        section = self._section(leg, dist)
        return section.Area if section is not None else 0.0

    def _freeEnd(self, leg, section, dist):
        """The free end of a cross section (the end of its last flat segment, square to the
        sheet): (edge, direction of the segment towards it, length of the segment), or None
        if it is not found."""
        if section is None or len(section.Faces) != 1:
            return None
        start = Part.Vertex(self.cornerPoint - leg.alongBend * dist)
        lines = [edge for edge in section.Edges if isinstance(edge.Curve, Part.Line)]
        ends = [edge for edge in lines if abs(edge.Length - self.thk) < _CORNER_TOL * 10
                and edge.distToShape(start)[0] > self.thk * 0.5]
        if len(ends) != 1:
            return None
        end = ends[0]
        sides = [edge for edge in lines if not edge.isSame(end) and any(
            (vertex.Point - other.Point).Length < _CORNER_TOL
            for vertex in edge.Vertexes for other in end.Vertexes)]
        if len(sides) != 2:
            return None
        side = min(sides, key=lambda edge: edge.Length)
        direction = _unit(end.CenterOfMass - side.CenterOfMass)
        across = _unit(end.Vertexes[1].Point - end.Vertexes[0].Point)
        return end, _unit(direction - across * direction.dot(across)), side.Length

    def _findSlope(self, leg):
        """Top edge of the last flat segment of `leg` next to the corner, if it is straight
        but not simply the wall's edge: a slope, a chamfer, or a step (the wall or rim is
        lower or higher there; parallel to the bend, `rate` 0). The miter carries it on.
        A dict: `point` and `normal` (out of the material) of its face, `direction` (of
        the segment, towards its free edge), `near` and `far` (where it runs, as distances
        from the corner), `rate` (how much longer the segment gets per distance from the
        corner), `end` (its points furthest from the corner), for a step `area` (of the
        undamaged section, `_stepArea`). None if there is none, or if
        the slope is the wall's side edge (an old miter cut, which comes down to the bend
        at the corner): that is replaced like other damage."""
        cropped = self._legShape(leg)
        if not cropped:
            return None
        found = []
        for face in cropped.Faces:
            if not isinstance(face.Surface, Part.Plane):
                continue
            normal = _unit(face.normalAt(0, 0))
            dists = [(self.cornerPoint - vertex.Point).dot(leg.alongBend)
                     for vertex in face.Vertexes]
            near, far = max(min(dists), 0.0), min(max(dists), leg.far)
            if far - near < self.thk or abs(normal.dot(leg.alongBend)) > 0.98:
                continue
            found.append((near, far, face, normal))
        ends = {}       # Several faces run over the same length.
        # The free edge nearest to the corner decides.
        for near, far, face, normal in sorted(found, key=lambda item: item[0]):
            # In the middle, or towards its ends if the leg is damaged below it there.
            for part in (0.5, 0.92, 0.08):
                middle = near + (far - near) * part
                if round(middle, 6) not in ends:
                    ends[round(middle, 6)] = self._freeEnd(
                        leg, self._section(leg, middle), middle)
                end = ends[round(middle, 6)]
                if end is not None:
                    break
            if end is None:
                continue
            edge, direction, length = end
            if (normal.dot(direction) < 0.1
                    or face.distToShape(Part.Vertex(edge.CenterOfMass))[0] > _CORNER_TOL * 10):
                continue
            result = {"point": edge.CenterOfMass, "normal": normal,
                      "direction": direction, "near": near, "far": far, "rate": 0.0,
                      "end": [vertex.Point for vertex in face.Vertexes
                              if (self.cornerPoint - vertex.Point).dot(
                                  leg.alongBend) > far - _CORNER_TOL]}
            if abs(normal.dot(leg.alongBend)) < 1e-6:
                result["area"] = self._stepArea(leg, end, middle, far)
                return result if result["area"] is not None else None
            rate = normal.dot(leg.alongBend) / normal.dot(direction)
            # Length of the segment where the two legs' last segments start to meet: next
            # to nothing at a side edge (one wall may overlap the other by the thickness).
            meet = self._startsMeet(leg, edge.CenterOfMass - direction * length)
            if (length - rate * (middle - near) < self.thk
                    or length - rate * (middle - meet) < self.thk * (0.1 + abs(rate))):
                continue
            result["rate"] = rate
            return result
        return None

    def _stepArea(self, leg, end, dist, far):
        """The free edge next to the corner, parallel to the bend (`end`: `_freeEnd` at
        `dist`; it runs up to `far`), belongs to a step if the same flat segment is longer
        or shorter further along the wall: then the area of the undamaged section at the
        step, else None. Where the section ends with another segment (e.g. an old relief
        that took the rim) it is damage."""
        if far > leg.far - self.thk:
            return None
        areas = []
        edge, direction, length = end
        start = edge.CenterOfMass - direction * length + leg.alongBend * dist
        for part in (0.02, 0.1, 0.3, 0.5, 0.75):
            other = far + (leg.far - far) * part
            found = self._freeEnd(leg, self._section(leg, other), other)
            if found is None:
                continue
            otherEdge, otherDirection, otherLength = found
            otherStart = (otherEdge.CenterOfMass - otherDirection * otherLength
                          + leg.alongBend * other)
            if (abs(otherLength - length) > self.thk * 0.01
                    and otherDirection.dot(direction) > 1 - 1e-6
                    and (otherStart - start).Length < _CORNER_TOL * 100):
                # As behind the step, but for the segment's length.
                areas.append(self._sectionArea(leg, other)
                             + self.thk * (length - otherLength))
        # The one found most often.
        return max(areas, default=None, key=lambda area: sum(
            1 for other in areas if abs(other - area) <= area * _CORNER_AREA_RTOL))

    def _dropStep(self, leg):
        """The clean section of `leg` has to lie behind its step: take it from the whole
        wall, and note in leg.step what the step then takes from the rebuilt leg: the
        planes (point, normal) of the step's edge and of its side."""
        slope, leg.slope = leg.slope, None
        end = Part.makeCompound([Part.Vertex(point) for point in slope["end"]])
        for face in self._legShape(leg).Faces:
            if not isinstance(face.Surface, Part.Plane):
                continue
            normal = _unit(face.normalAt(0, 0))
            if (normal.dot(leg.alongBend) > 0.1
                    and all(face.distToShape(vertex)[0] < _CORNER_TOL * 10
                            for vertex in end.Vertexes)
                    and max((vertex.Point - slope["point"]).dot(slope["normal"])
                            for vertex in face.Vertexes) > self.thk * 0.01):
                leg.step = [(slope["point"], slope["normal"]), (face.CenterOfMass, normal)]
                return

    def _cutStep(self, leg, solid):
        """`solid` without what leg.step takes away."""
        bound = solid.BoundBox
        size = bound.DiagonalLength + max((bound.Center - point).Length
                                          for point, _normal in leg.step)
        above, beside = [_halfSpace(point, -normal, size) for point, normal in leg.step]
        return solid.cut(above.common(beside))

    def _startsMeet(self, leg, start):
        """Distance from the corner (negative: past it) where the start lines of the last
        flat segments of both legs cross, seen on the flat face: `start` is a point of that
        of `leg`. If the other leg starts elsewhere, the one further towards the corner."""
        other = self.legs[0] if leg is self.legs[1] else self.legs[1]
        rate = other.towardBend.dot(leg.alongBend)
        offsets = [(start - self.cornerPoint).dot(leg.towardBend)]
        for part in (0.5, 0.3, 0.7):
            dist = other.far * part
            end = self._freeEnd(other, self._section(other, dist), dist)
            if end is not None:
                edge, direction, length = end
                offsets.append((edge.CenterOfMass - direction * length
                                - self.cornerPoint).dot(other.towardBend))
                break
        return min(-offset / rate for offset in offsets)

    def _profileAt(self, leg, dist):
        """The section at `dist` that is carried on towards the corner. Where the last
        segment gets longer that way (`_findSlope`) it is made long enough here;
        `_legSolid` cuts it at the slope."""
        section = self._section(leg, dist)
        if section is None:
            raise _cornerError("Could not find the bend cross section")
        if leg.slope is None or leg.slope["rate"] >= 0:
            return section
        end = self._freeEnd(leg, section, dist)
        if end is None or dist > leg.slope["far"]:
            raise _cornerError("The sloping edge of a wall is too short to carry it on")
        edge, direction, _length = end
        longer = -leg.slope["rate"] * (dist + 3.0 * section.BoundBox.DiagonalLength)
        # The same outline with its end moved out: the end edge and the two sides at it.
        points = [vertex.Point for vertex in edge.Vertexes]
        moved = [point + direction * longer for point in points]
        outline = [Part.makeLine(*moved)]
        for other in section.Edges:
            if other.isSame(edge):
                continue
            for point, newPoint in zip(points, moved):
                ends = [vertex.Point for vertex in other.Vertexes]
                if min((position - point).Length for position in ends) < _CORNER_TOL:
                    kept = max(ends, key=lambda position: (position - point).Length)
                    outline.append(Part.makeLine(kept, newPoint))
                    break
            else:
                outline.append(other)
        try:
            return Part.Face(Part.Wire(Part.__sortEdges__(outline)))
        except (Part.OCCError, ValueError):
            raise _cornerError("Could not carry on the sloping edge of a wall")

    def _findClean(self, leg):
        """Find the section closest to the corner from where the leg is undamaged, with
        the slope or step next to the corner, if any (`_findSlope`)."""
        leg.slope = self._findSlope(leg)
        try:
            self._findCleanSection(leg)
        except SheetMetalTools.SMException:
            if leg.slope is None or leg.slope["rate"] != 0:
                raise
            # Damage all along the step.
            self._dropStep(leg)
            self._findCleanSection(leg)

    def _findCleanSection(self, leg):
        """`_findClean` within leg.slope, or along the whole leg."""
        first, far = 0.0, leg.far
        if far < self.thk:
            raise _cornerError("Bend is too short to rebuild its corner")
        if leg.slope is not None:
            first, far = leg.slope["near"], leg.slope["far"]
            if leg.slope["rate"] == 0:
                far -= self.thk * 0.01      # Not in the step's side.

        def sectionArea(dist):
            """Area of the section, less what a sloping edge adds away from the corner."""
            area = self._sectionArea(leg, dist)
            if leg.slope is None or area == 0.0:
                return area
            return max(area - self.thk * leg.slope["rate"] * dist, 0.0)

        # Reference area: the area found most often among sections spread along the whole
        # bend (ties: the largest). Damaged sections (old reliefs, the ends of a bend
        # mitered at both ends, as on a box with walls leaning in) all differ; undamaged
        # ones are all the same, even when they are only a short part of the bend.
        samples = 41
        # Sampled spread out along the bend (bit-reversed order), stopping as soon as the
        # leading area is found more often than any other area still could be.
        order = sorted(range(samples), key=lambda index: int(format(index, "06b")[::-1], 2))
        areas = []

        def matches(area):
            return sum(1 for other in areas if abs(other - area) <= area * _CORNER_AREA_RTOL)

        if leg.slope is not None and leg.slope["rate"] == 0:
            # A step is short: an old relief can take most of it. Its area is known from
            # the wall behind it.
            areas, order = [leg.slope["area"]] * 2, []
        for done, index in enumerate(order, 1):
            areas.append(sectionArea(first + (far - first) * (index + 0.5) / samples))
            left = samples - done
            if done < 5 or left == 0:
                continue
            counts = [(matches(area), area) for area in areas if area > 0]
            if not counts:
                continue
            best, bestArea = max(counts)
            rivals = [number for number, area in counts
                      if abs(area - bestArea) > bestArea * _CORNER_AREA_RTOL]
            if best > left + max(rivals + [0]):
                break
        counts = [(matches(area), area) for area in areas if area > 0]
        if not counts:
            raise _cornerError("Could not find the bend cross section")
        count, referenceArea = max(counts)
        if count < 2:
            raise _cornerError("Could not find an undamaged section of the bend")

        def isClean(dist):
            difference = abs(sectionArea(dist) - referenceArea)
            return difference <= referenceArea * _CORNER_AREA_RTOL

        leg.isClean = isClean

        # Away from the corner, on a grid of `step`, find the first 3 consecutive clean
        # sections. Damage usually runs from the corner up to some distance: the grid is
        # searched by doubling the stride from the last damaged section and halving back
        # to the first clean one, which needs far fewer sections than walking every step
        # and finds the same one. If the next 2 sections are not clean as well, the
        # search goes on from the first damaged one after it.
        step = max(self.thk / 4.0, far / 400.0)
        grid = []
        dist = step
        while dist < far - step * 0.5:
            grid.append(dist)
            dist += step
        known = {}

        def cleanAt(index):
            if index not in known:
                known[index] = isClean(grid[index])
            return known[index]

        start = None
        lastBadIndex = -1
        stride = 1
        while start is None and lastBadIndex < len(grid) - 1:
            probe = min(lastBadIndex + stride, len(grid) - 1)
            if not cleanAt(probe):
                lastBadIndex = probe
                stride *= 2
                continue
            low, high = lastBadIndex, probe
            while high - low > 1:
                middle = (low + high) // 2
                if cleanAt(middle):
                    high = middle
                else:
                    low = middle
            after = high + 1
            while after < len(grid) and after <= high + 2 and cleanAt(after):
                after += 1
            if after == high + 3:
                start = high
                break
            if after >= len(grid):
                break
            lastBadIndex = after
            stride = 1
        if start is None:
            raise _cornerError("Could not find an undamaged section of the bend")
        lastBad = grid[start - 1] if start > 0 else 0.0
        firstGood = grid[start]
        low, high = lastBad, firstGood
        for _ in range(8):
            mid = (low + high) * 0.5
            if isClean(mid):
                high = mid
            else:
                low = mid
        # One more step: damage fading out at an angle (e.g. an old cut crossing the
        # bend obliquely) leaves slivers too small to see in the area right at the edge.
        leg.clean = min(max(high + step, self.thk * 0.5), far)
        leg.profile = self._profileAt(leg, leg.clean)

    # ---- Miter -----------------------------------------------------------------------------

    def _upright(self):
        """The direction square to both bend lines, on the side of the flat faces' normals:
        their normal, unless they slope against each other (`tilted`)."""
        if not self.tilted or self._view is not None:
            return self.faceNormal
        leg1, leg2 = self.legs
        upright = _unit(leg1.alongBend.cross(leg2.alongBend))
        return upright if upright.dot(leg1.normal + leg2.normal) > 0 else -upright

    def _ownSheets(self, size):
        """`flatSheet`; if the flat faces slope against each other each leg's own half, up to
        the miter."""
        if not self.tilted or self._view is not None:
            return [self.flatSheet(size)]
        sheets = []
        for index in range(2):
            with self._inPlane(index):
                sheets.append(self.flatSheet(size).common(
                    _halfSpace(*self.cutPlane(index, 0.0), size * 4.0)))
        return sheets

    def _cornerRegion(self, size=None):
        """Prism holding the corner beyond the two clean sections, `size` wide: what the
        miter replaces. Inside corners: only the part of the notch between the two clean
        sections and the two bend lines (the flat face around it stays out), and what
        leans over the flat face (`_leaningRegion`).
        """
        leg1, leg2 = self.legs
        upright = self._upright()
        if self.inside:
            region = self._notchRegion(size)
            leaning = self._leaningRegion(size)
            return region if leaning is None else region.fuse(leaning)
        apex = self._regionApex()
        side1 = _unit(upright.cross(leg1.alongBend))
        if side1.dot(leg2.alongBend) < 0:
            side1 = -side1
        side2 = _unit(upright.cross(leg2.alongBend))
        if side2.dot(leg1.alongBend) < 0:
            side2 = -side2
        big = self.size if size is None else size
        corners = [apex, apex + side1 * big, apex + side1 * big + side2 * big, apex + side2 * big]
        return _polygonFace([point - upright * big for point in corners]).extrude(
            upright * 2 * big)

    def _without(self, region):
        """The part without what the miter replaces: what lies in `region` (`_cornerRegion`)
        and belongs to this corner. The region runs through the whole part; what else is in
        it, above or below the corner (e.g. the base plate under the rims of a box, for the
        corner of their lips), stays."""
        around = [leg.profile for leg in self.legs]
        inner = None if self.inside else self._withinRims()
        if inner is not None:
            region = region.cut(inner)
        if self.inside:
            # The flat face lies beside the region: only what is on the bend lines.
            around += [Part.makeLine(self.cornerPoint,
                                     self.cornerPoint - leg.alongBend * leg.clean)
                       for leg in self.legs]
        else:
            around += self._ownSheets(1.5 * max(leg.clean for leg in self.legs))
        own, other = [], []
        for piece in self.shape.common(region).Solids:
            near = any(piece.distToShape(shape)[0] < _CORNER_TOL * 10 for shape in around)
            (own if near else other).append(piece)
        if not other:
            return self.shape.cut(region)
        return self.shape.cut(own) if own else self.shape.copy()

    def _withinRims(self):
        """Outside corners whose flat faces are two separate rims: the space within their
        inner edges, where the hat or box they belong to is; otherwise None."""
        size = self.size * 2.0
        starts = [self.cornerPoint - leg.alongBend * leg.clean for leg in self.legs]
        if self.tilted:
            with self._inPlane(0):
                across = self._acrossStrip(starts, flatOnly=True)
        elif self._flatSlot(size) is None:
            return None
        else:
            across = self._acrossStrip(starts, flatOnly=True)
        if across.Length > self.size * 0.5:
            return None
        upright = self._upright()
        inner = self.cornerPoint + across - upright * across.dot(upright)
        leg1, leg2 = self.legs
        return _polygonFace([point - upright * size for point in (
            inner, inner - leg1.alongBend * size,
            inner - (leg1.alongBend + leg2.alongBend) * size,
            inner - leg2.alongBend * size)]).extrude(upright * 2.0 * size)

    def _regionApex(self):
        """Outside corners: where the planes of the two clean sections cross in the flat
        face, the innermost point of the corner region."""
        leg1, leg2 = self.legs
        cosAngle = leg1.alongBend.dot(leg2.alongBend)
        determinant = 1 - cosAngle * cosAngle
        alpha = (-leg1.clean + cosAngle * leg2.clean) / determinant
        beta = (-leg2.clean + cosAngle * leg1.clean) / determinant
        return self.cornerPoint + leg1.alongBend * alpha + leg2.alongBend * beta

    def _acrossBend(self, leg):
        """`towardBend` seen along `_upright`."""
        if not self.tilted or self._view is not None:
            return leg.towardBend
        across = _unit(self._upright().cross(leg.alongBend))
        return across if across.dot(leg.towardBend) > 0 else -across

    def _notchRegion(self, size=None):
        """Inside corner: prism over the part of the notch bounded by the two bend lines
        and the two clean sections."""
        leg1, leg2 = self.legs
        corner = self.cornerPoint
        upright = self._upright()
        across1, across2 = [self._acrossBend(leg) for leg in self.legs]
        start1 = corner - leg1.alongBend * leg1.clean    # On bend line 1, at its section.
        start2 = corner - leg2.alongBend * leg2.clean
        # The sections run from the bend lines into the notch (towards the bends); they
        # meet at start1 + towardBend1 * along1 = start2 + towardBend2 * along2.
        cosAngle = across1.dot(across2)
        offset = start2 - start1
        along1 = offset.dot(across1)
        along2 = offset.dot(across2)
        along2 = (along2 - along1 * cosAngle) / (cosAngle * cosAngle - 1)
        far = start2 + across2 * along2
        big = self.size if size is None else size
        return _polygonFace([point - upright * big
                             for point in (corner, start1, far, start2)]).extrude(
            upright * 2 * big)

    def _leaningRegion(self, size=None):
        """Inside corner: the space over (and under) the flat face at the corner that walls
        bent by more than 90 degrees reach into, between the two clean sections; None if
        they do not lean over it."""
        upright = self._upright()
        backs = [max(-min((point - self.cornerPoint).dot(self._acrossBend(leg))
                          for point in _outline(leg.profile)), 0.0) for leg in self.legs]
        if max(backs) < _CORNER_TOL * 10:
            return None
        big = self.size if size is None else size
        # Where one wall ran past the other: by its thickness and an old gap.
        area = None
        for leg, back in zip(self.legs, backs):
            along, across = -leg.alongBend, self._acrossBend(leg)
            rect = _polygonFace([self.cornerPoint + along * s + across * w for s, w in (
                (-big, -back - 3.0 * self.thk), (leg.clean, -back - 3.0 * self.thk),
                (leg.clean, big), (-big, big))])
            area = rect if area is None else area.common(rect)
        area.translate(upright * -big)
        around = area.extrude(upright * 2.0 * big)
        if self.tilted:
            return around.cut(self._ownSheets(big * 4))
        sheet = _polygonFace([self.cornerPoint + self.legs[0].alongBend * sign1 * big * 4
                              + self.legs[1].alongBend * sign2 * big * 4
                              for sign1, sign2 in ((1, 1), (1, -1), (-1, -1), (-1, 1))])
        return around.cut(sheet.extrude(self.faceNormal * -self.thk))

    def _flatFill(self, size):
        """Flat part of the sheet at the corner, to fill (e.g. an old relief): up to the
        clean sections. Inside corners: the flat face around the notch.

        Outside corners: only damage open to the bend lines is filled. Other openings are
        left as they are: holes in the sheet, and the space beyond a narrow strip (on
        obtuse corners the clean sections meet far inside, past the strip's inner edge)."""
        if self.tilted and self._view is None:
            # Each leg's half in its own plane, up to the miter.
            halves = []
            for index in range(2):
                with self._inPlane(index):
                    halves += self._flatFill(size).common(
                        _halfSpace(*self.cutPlane(index, 0.0), size * 4.0)).Solids
            return Part.makeCompound(halves)
        slot = self._flatSlot(size)
        if self.inside:
            flat = self.flatSheet(max(leg.clean for leg in self.legs))
            if slot is not None:
                # Two rims around the notch: not past their outer edges.
                starts = [self.cornerPoint - leg.alongBend * leg.clean for leg in self.legs]
                within = self._wedge(size)
                within.translate(self._acrossStrip(starts, flatOnly=True))
                flat = flat.common(within).cut(slot)
            return flat
        region = self._cornerRegion(size=size)
        flat = self.flatSheet(size).common(region)
        middle = self.faceNormal * (-self.thk / 2.0)
        starts = [self.cornerPoint - leg.alongBend * leg.clean for leg in self.legs]
        bendLines = Part.makeCompound([Part.makeLine(self.cornerPoint + middle, start + middle)
                                       for start in starts])
        # Beyond the strip: further from both bend lines than it is wide at the sections.
        beyond = self.flatSheet(size)
        beyond.translate(self._acrossStrip(starts, middle))
        apex = Part.Vertex(self._regionApex() + middle)
        openings = []
        for missing in flat.cut(self.shape).Solids:
            if missing.Volume < (self.thk * 0.01) ** 3:
                continue
            if missing.distToShape(bendLines)[0] > _CORNER_TOL * 10:
                openings.append(missing)
            elif missing.distToShape(apex)[0] < _CORNER_TOL * 10:
                # Damage open to the space beyond the strip: filled up to its width.
                openings += [part for part in missing.common(beyond).Solids
                             if part.Volume > (self.thk * 0.01) ** 3]
        if slot is not None:
            openings.append(slot)
        return flat.cut(openings) if openings else flat

    def _flatSlot(self, size):
        """The gap between the flat faces of the two legs if they are separate at the corner,
        carried on past the corner point: solid through the sheet, None if they are joined.

        They are separate where the flat faces are the rims of a hat or box whose rims are
        bent once more: the gap between them belongs to the hat's or box's own corner and
        stays as it is."""
        middle = self.faceNormal * (-self.thk / 2.0)
        starts = [self.cornerPoint - leg.alongBend * leg.clean for leg in self.legs]
        across = self._acrossStrip(starts, flatOnly=True)
        if across.Length > self.size * 0.5:
            return None             # No strips: a plate up to the edge of the part.
        side = _unit(across.cross(self.faceNormal))
        sheet = self._midSection(self.cornerPoint + middle, self.faceNormal, size)
        if self.tilted:
            sheet = sheet.common(_halfSpace(*self.cutPlane(self._view, 0.0), size * 4.0))
        ends = [[], []]             # Along `across`: what bounds the gap on each side.
        samples = 24
        for number in range(samples):
            point = self.cornerPoint + middle + across * ((number + 0.5) / samples)
            if any(face.distToShape(Part.Vertex(point))[0] < _CORNER_TOL
                   for face in sheet.Faces):
                return None         # Joined.
            for sign, found in zip((1, -1), ends):
                ray = Part.makeLine(point, point + side * sign * size)
                hits = [vertex.Point for vertex in sheet.common(ray).Vertexes]
                found.append(min(hits, key=lambda hit: (hit - point).Length) if hits else None)
        lines = [_straightRun(found) for found in ends]
        if self.tilted:
            # The other flat face is not in this plane: as its mirror image.
            own = 0 if side.dot(self.legs[self._view].alongBend) < 0 else 1
            if lines[own] is not None:
                lines[1 - own] = tuple(
                    vector - side * (2.0 * (vector - origin).dot(side)) for vector, origin in
                    zip(lines[own], (self.cornerPoint, FreeCAD.Vector())))
        if None in lines:
            # Nothing left of it between two reliefs: the gap asked for.
            lines = [(self.cornerPoint + middle + side * sign * self.gap / 2.0, across)
                     for sign in (1, -1)]
        corners = []
        for point, direction in lines:
            rate = direction.dot(across) / across.Length
            if abs(rate) < 1e-3 * direction.Length:
                return None
            start = (self.cornerPoint - point).dot(across) / across.Length
            corners += [[point + direction * ((start + reach) / rate) for reach in
                         (-size, across.Length + size)]]
        # Up to where the two sides meet, if they are not parallel.
        (first1, last1), (first2, last2) = corners
        widths = [(first1 - first2).dot(side), (last1 - last2).dot(side)]
        if max(widths) < _CORNER_TOL:
            return None
        if min(widths) < 0:
            share = widths[0] / (widths[0] - widths[1])
            meet = first1 + (last1 - first1) * share
            outline = [first1, first2, meet] if widths[0] > 0 else [last1, last2, meet]
        else:
            outline = [first1, last1, last2, first2]
        return _polygonFace([point + self.faceNormal * self.thk for point in outline]).extrude(
            self.faceNormal * (-2.0 * self.thk))

    def _midSection(self, point, normal, size):
        """The part cut at the plane through `point`: the faces there."""
        plane = Part.makePlane(2.0 * size, 2.0 * size, FreeCAD.Vector(0, 0, 0), normal)
        plane.translate(point - plane.BoundBox.Center)
        return self.shape.common(plane)

    def _acrossStrip(self, starts, middle=None, flatOnly=False):
        """Outside corners: from the corner point to where the inner edges of the flat
        strips cross, `starts` being the points of the bend lines at the clean sections:
        each strip as wide as it is there (from the bend line to the first opening).
        `flatOnly`: up to where its flat face ends, without a bend that follows, the widest
        found also further along the leg (next to the corner the gap between two rims can
        cut it short); otherwise measured `middle` below the face."""
        shape = self.shape
        if flatOnly:
            middle = FreeCAD.Vector()
            shape = Part.makeCompound([
                face for face in shape.Faces if isinstance(face.Surface, Part.Plane)
                and abs(face.Surface.Axis.dot(self.faceNormal)) > 1 - 1e-6
                and abs((face.Surface.Position - self.cornerPoint).dot(self.faceNormal))
                < _CORNER_TOL * 10])
        widths = []
        legs = list(zip(self.legs, starts))
        if self._view is not None:
            # The other leg is a mirror image here.
            leg = self.legs[self._view]
            legs = [(leg, self.cornerPoint - leg.alongBend * leg.clean)] * 2
        for leg, start in legs:
            back = max(leg.far - leg.clean, 0.0)
            lengths = []
            for share in (0.0, 0.25, 0.5, 0.75) if flatOnly else (0.0,):
                point = start - leg.alongBend * back * share + middle
                ray = Part.makeLine(point, point - leg.towardBend * self.size)
                lengths += [edge.Length for edge in shape.common(ray).Edges
                            if min((vertex.Point - point).Length
                                   for vertex in edge.Vertexes) < self.thk * 0.01]
            widths.append(max(lengths or [self.size]))
        # The point with these distances from both bend lines.
        leg1, leg2 = self.legs
        back2 = widths[0] / leg1.towardBend.dot(leg2.alongBend)
        back1 = widths[1] / leg2.towardBend.dot(leg1.alongBend)
        return -(leg1.alongBend * back1 + leg2.alongBend * back2)

    def flatSheet(self, size):
        """The flat sheet at the corner, up to `size` from the corner point (along the
        bend lines). Outside corners: the wedge between the bend lines. Inside corners:
        all around the corner except the notch."""
        leg1, leg2 = self.legs
        corner = self.cornerPoint
        wedge = [corner, corner - leg1.alongBend * size,
                 corner - (leg1.alongBend + leg2.alongBend) * size,
                 corner - leg2.alongBend * size]
        if not self.inside:
            return self._wedge(size)
        square = _polygonFace([corner + leg1.alongBend * sign1 * size
                               + leg2.alongBend * sign2 * size
                               for sign1, sign2 in ((1, 1), (1, -1), (-1, -1), (-1, 1))])
        notch = _polygonFace([point - self.faceNormal * self.thk for point in wedge]).extrude(
            self.faceNormal * 3 * self.thk)
        return square.extrude(self.faceNormal * -self.thk).cut(notch)

    def _wedge(self, size):
        """The sheet's thickness between the two bend lines, on the side they run to."""
        leg1, leg2 = self.legs
        corner = self.cornerPoint
        return _polygonFace([corner, corner - leg1.alongBend * size,
                             corner - (leg1.alongBend + leg2.alongBend) * size,
                             corner - leg2.alongBend * size]).extrude(
            self.faceNormal * -self.thk)

    def _coverLegs(self, gap, overlap="None"):
        """Move the clean sections back until the corner region holds both legs from their
        sections up to their cut planes: each leg can reach along the other leg's bend line
        (inside corners, and rims or walls that lean over the flat face), and what is left
        of the old one there would stay in the gap. Returns whether one was moved."""
        legs = self.legs
        moved = False
        for _ in range(3):
            changed = False
            for index, leg in enumerate(legs):
                other = legs[1 - index]
                need = (max(-(point - self.cornerPoint).dot(other.alongBend)
                            for point in _outline(self._legSolid(index, gap, overlap)))
                        + self.thk * 0.1)
                if need > other.clean + _CORNER_TOL and (self.inside or need <= other.far):
                    self._moveClean(other, need)
                    changed = moved = True
            if not changed:
                break
        return moved

    def _moveClean(self, leg, clean):
        """Take the clean section of `leg` further from the corner, at `clean`."""
        if clean > leg.far:
            raise _cornerError("Miter gap is too large for this bend")
        if leg.slope is not None and leg.slope["rate"] == 0 and (
                clean > leg.slope["far"] - self.thk * 0.01):
            self._dropStep(leg)
            self._findCleanSection(leg)
            clean = max(clean, leg.clean)
        if leg.isClean is not None and not leg.isClean(clean):
            # Not through a hole in the wall: on to its far side.
            step = self.thk / 4.0
            for number in range(1, int((leg.far - clean) / step)):
                if leg.isClean(clean + number * step):
                    clean += (number + 1) * step
                    break
        leg.clean = clean
        leg.profile = self._profileAt(leg, clean)

    # ---- Flanges and the seam --------------------------------------------------------------

    def _flange(self, leg):
        """The flat flange after the bend of `leg`, from the bend faces of the part:
        sets leg.flangeNormal (away from the bend axis), leg.tangent (on the bend's inner
        surface where the flange starts), leg.flangeDir (in the flange, away from the
        bend) and leg.flangeMid (on the flange's middle surface)."""
        if leg.flangeNormal is not None:
            return
        surface = leg.cyl.Surface
        axis = _unit(surface.Axis)
        center = surface.Center
        # Selected face is the bend's inner surface if its normal (out of the material)
        # points to the bend axis.
        toBase = _unit(self.cornerPoint - center - axis * (self.cornerPoint - center).dot(axis))
        inner = surface.Radius if leg.normal.dot(toBase) < 0 else surface.Radius - self.thk
        if inner <= -_CORNER_TOL:
            raise _cornerError("Could not find the bend radius")
        baseFoot = center + toBase * inner
        tolerance = _CORNER_TOL * 10
        found = None
        for face in self.shape.Faces:
            plane = face.Surface
            if not isinstance(plane, Part.Plane):
                continue
            normal = _unit(plane.Axis)
            if abs(normal.dot(axis)) > 1e-6:
                continue
            offset = (plane.Position - center).dot(normal)
            if offset < 0:
                normal, offset = -normal, -offset
            if (abs(offset - inner) > tolerance
                    and abs(offset - inner - self.thk) > tolerance):
                continue
            foot = center + normal * inner
            if (foot - baseFoot).Length < tolerance:
                continue        # The flat face the bend starts from.
            # Only faces touching this bend (a vertex on its tangent line), not another
            # face in the same plane.
            touches = any(abs((vertex.Point - center).cross(axis).Length - offset) < tolerance
                          and abs((vertex.Point - center).dot(normal) - offset) < tolerance
                          for vertex in face.Vertexes)
            if touches:
                found = normal
                break
        if found is None:
            raise _cornerError("Could not find the flange after a bend")
        leg.flangeNormal = found
        leg.tangent = center + found * inner
        turn = toBase.cross(found)
        if turn.Length < 1e-6:
            raise _cornerError("Bends of 0 or 180 degrees are not supported")
        leg.flangeDir = _unit(_unit(turn).cross(found))
        leg.flangeMid = leg.tangent + found * (self.thk / 2.0)
        leg.innerRadius = inner
        leg.bendAngle = math.acos(max(-1.0, min(1.0, toBase.dot(found))))
        leg.selectedOuter = leg.normal.dot(toBase) > 0

    def _seam(self):
        """Where the two flanges meet: sets per leg `seamAway` (in the flange,
        perpendicular to the seam line, from the seam towards the kept flange),
        `seamOut` (flange normal pointing away from the other flange) and `seamInner` (a
        point on the flange surface facing the other flange); and self.seamDir (along the
        seam line)."""
        legs = self.legs
        for leg in legs:
            self._flange(leg)
        direction = legs[0].flangeNormal.cross(legs[1].flangeNormal)
        if direction.Length < 1e-6:
            raise _cornerError("The two flanges are parallel")
        self.seamDir = _unit(direction)
        for leg in legs:
            away = _unit(leg.flangeNormal.cross(self.seamDir))
            rate = away.dot(leg.alongBend)
            if abs(rate) < 1e-6:
                raise _cornerError("A bend runs parallel to the seam of the flanges")
            leg.seamAway = -away if rate > 0 else away
        for index, leg in enumerate(legs):
            other = legs[1 - index]
            facing = leg.flangeNormal.dot(other.seamAway)
            leg.seamOut = -leg.flangeNormal if facing > 0 else leg.flangeNormal
            leg.seamInner = leg.flangeMid - leg.seamOut * (self.thk / 2.0)

    def _seamLine(self, offset1, offset2):
        """A point on the line where the planes of both flanges, each moved `offset` along
        its seamOut from its inner surface, meet."""
        legs = self.legs
        normals = [legs[0].seamOut, legs[1].seamOut, self.seamDir]
        values = [legs[0].seamOut.dot(legs[0].seamInner) + offset1,
                  legs[1].seamOut.dot(legs[1].seamInner) + offset2,
                  self.seamDir.dot(self.cornerPoint)]
        matrix = FreeCAD.Matrix(normals[0].x, normals[0].y, normals[0].z, 0,
                                normals[1].x, normals[1].y, normals[1].z, 0,
                                normals[2].x, normals[2].y, normals[2].z, 0,
                                0, 0, 0, 1)
        return matrix.inverse().multVec(FreeCAD.Vector(*values))

    def seamPlane(self):
        """The plane splitting the angle between the two flanges, through the lines
        where their inner and outer surfaces meet: (point, normal), the normal pointing
        from leg 1 to leg 2."""
        self._seam()
        inner = self._seamLine(0.0, 0.0)
        outer = self._seamLine(self.thk, self.thk)
        if (outer - inner).Length < _CORNER_TOL:
            normal = _unit(self.legs[1].seamAway - self.legs[0].seamAway)
        else:
            normal = _unit(self.seamDir.cross(outer - inner))
        if normal.dot(self.legs[1].seamAway) < 0:
            normal = -normal
        return inner, normal

    def overlapIndex(self, overlap):
        """Index of the leg that overlaps (runs past the other and covers its edge) for
        `overlap` "Left" / "Right", as seen from outside the corner with the flat face
        down; None for an open corner."""
        if overlap not in ("Left", "Right"):
            return None
        self._seam()
        leg1, leg2 = self.legs
        outward = leg1.alongBend + leg2.alongBend
        if self.inside:
            outward = -outward
        view = -_unit(outward)
        up = self.faceNormal
        if (leg1.tangent - self.cornerPoint).dot(up) < 0:
            up = -up
        right = view.cross(up)
        rightLeg = 0 if (-leg1.alongBend).dot(right) > (-leg2.alongBend).dot(right) else 1
        return rightLeg if overlap == "Right" else 1 - rightLeg

    def limitPlane(self, index, gap, overlap="None"):
        """How far towards the other leg leg `index` may go: (point, normal), the normal
        pointing away from the leg.
        - open corner: up to `gap` / 2 from the seam plane;
        - overlapping leg: up to the outer surface of the other flange;
        - overlapped leg: up to `gap` from the inner surface of the other flange, or from
          its end where that flange ends first (walls at a flat angle to each other)."""
        self._seam()
        other = self.legs[1 - index]
        cover = self.overlapIndex(overlap)
        if cover is None:
            point, normal = self.seamPlane()
            if index == 1:
                normal = -normal
            return point - normal * (gap / 2.0), normal
        if cover == index:
            return other.seamInner + other.seamOut * self.thk, other.seamOut
        limit = other.seamInner - other.seamOut * gap, other.seamOut
        # Less than 90 degrees between the outward sides: the overlapping flange ends before
        # it covers the whole edge, and its inner surface, carried on, would hold this leg
        # back far from it. Then this leg stops where its square end is `gap` from the
        # overlapping flange itself. Distances along the flanges from their inner seam line.
        leg = self.legs[index]
        cosAngle = leg.seamOut.dot(other.seamOut)
        sinAngle = math.sqrt(max(0.0, 1.0 - cosAngle * cosAngle))
        if cosAngle < 1e-6 or sinAngle < 1e-6:
            return limit
        end = self.thk * sinAngle / (1.0 + cosAngle)        # Of the overlapping flange.
        back = max(end * cosAngle + gap, min(gap / sinAngle, end / cosAngle))
        if back > (self.thk * cosAngle + gap) / sinAngle:
            return limit
        return self._seamLine(0.0, 0.0) + leg.seamAway * back, -leg.seamAway

    def endPlane(self, index, gap, overlap="None"):
        """Square end of the flange of leg `index`: (point, normal), the normal pointing
        away from the leg. Perpendicular to the flange, parallel to the seam, as far
        towards the corner as `limitPlane` allows."""
        leg = self.legs[index]
        limitPoint, limitNormal = self.limitPlane(index, gap, overlap)
        endNormal = -leg.seamAway
        rate = limitNormal.dot(endNormal)
        if rate < 1e-6:
            raise _cornerError("The flanges do not meet")
        # The end edges on both flange surfaces stay on the allowed side.
        reach = (limitNormal.dot(leg.seamInner - limitPoint)
                 + max(0.0, self.thk * limitNormal.dot(leg.seamOut)))
        return leg.seamInner - endNormal * (reach / rate), endNormal

    def bendEndPlane(self, index):
        """Outside corners: the end of the bend of leg `index`, perpendicular to its bend
        edge, through the corner point (where the bend edges meet): (point, normal), the
        normal pointing away from the leg."""
        return self.cornerPoint, self.legs[index].alongBend

    def legPlanes(self, index, gap, overlap="None"):
        """Planes cutting leg `index`: (bend part, flange part), lists of (point, normal),
        normals pointing away from the leg. The flange is cut square (`endPlane`).
        Outside corners: the bend ends square to its bend edge at the corner point
        (`bendEndPlane`); the bends do not meet. Inside corners: the bends lie on each
        other in the notch; they meet on the plane between the bend lines (`cutPlane`)
        and are cut like their flange and where it is limited (`limitPlane`)."""
        end = self.endPlane(index, gap, overlap)
        if self.closed:
            # Closed around a relief (`buildRelieved`): the bends meet, also with a gap.
            return [self.cutPlane(index, 0.0)], [end]
        if not self.inside:
            return [self.bendEndPlane(index)], [end]
        return [self.cutPlane(index, gap), end, self.limitPlane(index, gap, overlap)], [end]

    def _clearCut(self, gap, overlap):
        """Move the clean sections back until each lies completely on its leg's side of
        its cut planes. Otherwise a cut plane would run through the original leg behind
        the clean section, which the miter keeps: material would stay where the leg is
        cut away. This happens with gaps larger than the original one, on sharp or obtuse
        base angles, and where the flange ends far from the corner."""
        for index, leg in enumerate(self.legs):
            for _ in range(5):
                move = 0.0
                pieces = self._legParts(index, gap, overlap)
                slope = leg.slope
                if (slope is not None and slope["rate"] > 0 and leg.clean < slope["far"]
                        and any((point - planePoint).dot(planeNormal) > -self.thk * 0.01
                                for point in slope["end"]
                                for planePoint, planeNormal in pieces[-1][1])):
                    # The segment gets longer behind the section and reaches past its cut
                    # plane there (walls leaning in).
                    move = slope["far"] - leg.clean + self.thk * 0.05
                for part, planes in pieces:
                    for planePoint, planeNormal in planes:
                        rate = leg.alongBend.dot(planeNormal)
                        if rate < 1e-6:
                            continue
                        excess = max((point - planePoint).dot(planeNormal)
                                     for point in _outline(part))
                        if excess <= -self.thk * 0.01:
                            continue
                        needed = (excess + self.thk * 0.05) / rate
                        if (slope is not None and slope["rate"] > 0 and part is pieces[-1][0]
                                and leg.clean < slope["far"]):
                            # The segment gets longer on the way back, up to `far`.
                            rate -= slope["rate"] * slope["direction"].dot(planeNormal)
                            rest = slope["far"] - leg.clean + self.thk * 0.05
                            needed = max(needed, min((excess + self.thk * 0.05) / rate, rest)
                                         if rate > 1e-6 else rest)
                        move = max(move, needed)
                if move <= 0.0:
                    break
                self._moveClean(leg, leg.clean + move)

    def _splitProfile(self, leg):
        """(bend part, flange part) of the clean section of `leg`: split where the flange
        leaves the bend. Either may be None."""
        self._flange(leg)
        # The bend lies around its axis, before the flange's start line. Looked at that line
        # alone, a rim bent back past it would count as bend.
        before = leg.profile.common(_halfSpace(leg.tangent, leg.flangeDir, self.size))
        bend = before.common(self._bendDisc(leg, leg.cyl.Surface.Center, leg.innerRadius))
        flange = leg.profile.cut(bend) if bend.Faces else leg.profile
        return (bend if bend.Faces else None), (flange if flange.Faces else None)

    def _bendDisc(self, leg, center, inner):
        """Cylinder around the bend axis of `leg` through `center`, up to the bend's outer
        radius: holds the bend, but no flat segment further along the section."""
        axis = leg.alongBend
        center = center + axis * (self.cornerPoint - center).dot(axis)
        return Part.makeCylinder(inner + self.thk * (1 + 1e-3), 2.0 * self.size,
                                 center - axis * self.size, axis)

    def _upperSegments(self, leg):
        """The segments of the clean section of `leg` beyond its first flange (as on a
        hat profile: wall, upper bend, rim), in order: a list of ("bend", center, inner
        radius, start point, start direction) and ("plane", inner point, normal,
        direction): the plane's surface nearest to its bend's axis through `inner
        point`, `normal` pointing away from that axis (the material lies between 0 and
        the thickness along it), `direction` along the segment away from its bend. Each
        bend starts where the previous flat segment ends: at `start point`, on that
        segment's inner surface line, `start direction` being that segment's direction.
        Found from the section's arcs: a further bend is a pair of coaxial arcs tangent
        to the previous flat segment. Empty if the section has none."""
        cached = getattr(leg, "upper", None)
        if cached is not None and cached[0] == leg.clean:
            return cached[1]
        self._flange(leg)
        tolerance = _CORNER_TOL * 100
        along = leg.alongBend
        origin = self.cornerPoint - along * leg.clean     # In the section's plane.

        def inSection(point):
            return point + along * (origin - point).dot(along)

        groups = []
        for edge in leg.profile.Edges:
            curve = edge.Curve
            if not isinstance(curve, Part.Circle):
                continue
            if abs(abs(_unit(curve.Axis).dot(along)) - 1) > 1e-6:
                continue
            center = inSection(curve.Center)
            for group in groups:
                if (group["center"] - center).Length < tolerance:
                    group["arcs"].append(edge)
                    break
            else:
                groups.append({"center": center, "arcs": [edge]})
        baseCenter = inSection(leg.cyl.Surface.Center)
        groups = [group for group in groups if (group["center"] - baseCenter).Length > tolerance]
        segments = []
        point, direction, normal = inSection(leg.tangent), leg.flangeDir, leg.flangeNormal
        while groups:
            best = None
            for group in groups:
                center = group["center"]
                ahead = (center - point).dot(direction)
                if ahead <= tolerance:
                    continue
                inner = min(arc.Curve.Radius for arc in group["arcs"])
                offset = (center - point).dot(normal)
                if (abs(offset + inner) > tolerance
                        and abs(offset - self.thk - inner) > tolerance):
                    continue        # Not tangent to this flat segment.
                if best is None or ahead < best[0]:
                    best = (ahead, group, inner)
            if best is None:
                break
            ahead, group, inner = best
            groups.remove(group)
            center = group["center"]
            start = point + direction * ahead
            arc = max((arc for arc in group["arcs"] if abs(arc.Curve.Radius - inner) < tolerance),
                      key=lambda arc: arc.Length)
            ends = [inSection(vertex.Point) for vertex in arc.Vertexes]
            if len(ends) != 2:
                break
            # The end on the previous segment touches its inner or outer surface at
            # `start`; the other end is where the next flat segment begins.
            touch = min(ends, key=lambda end: min((end - start).Length,
                                                  (end - start - normal * self.thk).Length))
            nextPoint = ends[1] if touch is ends[0] else ends[0]
            nextNormal = _unit(nextPoint - center)
            nextDirection = _unit(along.cross(nextNormal))
            rate = nextDirection.dot(nextPoint - touch)
            if abs(rate) < tolerance:
                if nextDirection.dot(direction) > 0:      # Half a turn: back the other way.
                    nextDirection = -nextDirection
            elif rate < 0:
                nextDirection = -nextDirection
            segments.append(("bend", center, inner, start, direction))
            segments.append(("plane", nextPoint, nextNormal, nextDirection))
            point, direction, normal = nextPoint, nextDirection, nextNormal
        leg.upper = (leg.clean, segments)
        return segments

    def _segmentEnd(self, index, number, gap):
        """Cut plane of the flat segment `number` (index in `_upperSegments`) of leg
        `index`, against the same segment of the other leg: (point, normal), the normal
        pointing away from the leg; None if the other leg has no such segment. Both in
        one plane (a hat's rims): they meet on the plane through the point where their
        start lines cross, splitting the angle between the legs, `gap` / 2 back on each
        side. Otherwise: an open miter as for the flanges (`endPlane`), square to the
        segment, `gap` / 2 from the plane between the two segments."""
        own = self._upperSegments(self.legs[index])
        other = self._upperSegments(self.legs[1 - index])
        if number >= len(other) or other[number][0] != "plane":
            return None
        segs = [own[number], other[number]] if index == 0 else [other[number], own[number]]
        legs = self.legs
        points = [seg[1] for seg in segs]
        normals = [seg[2] for seg in segs]
        crossing = normals[0].cross(normals[1])
        if crossing.Length < 1e-6:
            # Parallel: the start lines (along each bend line) cross in their plane.
            leg1, leg2 = legs
            offset = points[0] - points[1]
            cosAngle = leg1.alongBend.dot(leg2.alongBend)
            denominator = 1.0 - cosAngle * cosAngle
            if denominator < 1e-9:
                return None
            along1 = leg1.alongBend.dot(offset)
            along2 = leg2.alongBend.dot(offset)
            meet = points[0] + leg1.alongBend * ((cosAngle * along2 - along1) / denominator)
            normal = leg1.alongBend - leg2.alongBend
            normal = _unit(normal - normals[0] * normal.dot(normals[0]))
            if index == 1:
                normal = -normal
            return meet - normal * (gap / 2.0), normal
        # Two planes at an angle: the seam as for the flanges (`_seam`, `seamPlane`,
        # `limitPlane`, `endPlane` with overlap None).
        seamDir = _unit(crossing)
        away, out, inner = [], [], []
        for seg, leg in zip(segs, legs):
            direction = _unit(seg[2].cross(seamDir))
            rate = direction.dot(leg.alongBend)
            if abs(rate) < 1e-6:
                return None
            away.append(-direction if rate > 0 else direction)
        for k in range(2):
            facing = normals[k].dot(away[1 - k])
            out.append(-normals[k] if facing > 0 else normals[k])
            mid = points[k] + normals[k] * (self.thk / 2.0)
            inner.append(mid - out[k] * (self.thk / 2.0))

        def seamLine(offset):
            matrix = FreeCAD.Matrix(out[0].x, out[0].y, out[0].z, 0,
                                    out[1].x, out[1].y, out[1].z, 0,
                                    seamDir.x, seamDir.y, seamDir.z, 0,
                                    0, 0, 0, 1)
            values = FreeCAD.Vector(out[0].dot(inner[0]) + offset,
                                    out[1].dot(inner[1]) + offset,
                                    seamDir.dot(self.cornerPoint))
            return matrix.inverse().multVec(values)

        innerLine, outerLine = seamLine(0.0), seamLine(self.thk)
        if (outerLine - innerLine).Length < _CORNER_TOL:
            seamNormal = _unit(away[1] - away[0])
        else:
            seamNormal = _unit(seamDir.cross(outerLine - innerLine))
        if seamNormal.dot(away[1]) < 0:
            seamNormal = -seamNormal
        if index == 1:
            seamNormal = -seamNormal
        limitPoint = innerLine - seamNormal * (gap / 2.0)
        endNormal = -away[index]
        rate = seamNormal.dot(endNormal)
        if rate < 1e-6:
            return None
        reach = (seamNormal.dot(inner[index] - limitPoint)
                 + max(0.0, self.thk * seamNormal.dot(out[index])))
        return inner[index] - endNormal * (reach / rate), endNormal

    def _upperBendEnd(self, index, number, gap):
        """Cut plane (point, normal) of the further bend `number` (index in
        `_upperSegments`) of leg `index` if its corner is an outside corner on the flat
        segments after it (a box's rims): as the base bends it ends square to its bend
        line, at its rim's corner; the bends do not meet. None otherwise (a hat's rims:
        the bend ends square where its wall ends)."""
        own = self._upperSegments(self.legs[index])
        other = self._upperSegments(self.legs[1 - index])
        if min(len(own), len(other)) <= number + 1:
            return None
        rim, otherRim = own[number + 1], other[number + 1]
        along = self.legs[index].alongBend
        if (rim[0] != "plane" or otherRim[0] != "plane"
                or rim[3].dot(self.legs[1 - index].alongBend) > -1e-6):
            return None
        end = self._segmentEnd(index, number + 1, gap)
        if end is None:
            return None
        return self._squareEnd(rim[1], along, end)

    def _mirrored(self, own, number, index):
        """Whether the further bend `number` starts at the same place on both legs, seen
        from the miter plane."""
        other = self._upperSegments(self.legs[1 - index])
        if number >= len(other):
            return False
        point, normal = self.miterPlane()
        start = own[number][3]
        start = start - normal * (2.0 * (start - point).dot(normal))
        return ((other[number][3] - start).cross(self.legs[1 - index].alongBend).Length
                < _CORNER_TOL * 10)

    @staticmethod
    def _squareEnd(point, along, plane):
        """Cut plane square to the line through `point` along `along`, where that line
        meets `plane` (point, normal)."""
        rate = along.dot(plane[1])
        if rate < 1e-6:
            return plane
        return point + along * ((plane[0] - point).dot(plane[1]) / rate), along

    def _legParts(self, index, gap, overlap="None"):
        """The clean section of leg `index` split into its pieces, each with the planes
        that cut it: [(face, [(point, normal), ...]), ...]. The bend (`legPlanes`), the
        flange (`legPlanes`), and beyond the flange the further segments of the section
        (`_upperSegments`, e.g. a hat's upper bend and rim): a further bend ends square
        to its bend line where the flat segment before it ends (a box's upper bend:
        `_upperBendEnd`), a
        further flat segment at its own miter with the other leg's (`_segmentEnd`)."""
        leg = self.legs[index]
        bendPlanes, flangePlanes = self.legPlanes(index, gap, overlap)
        bendPart, rest = self._splitProfile(leg)
        parts = []
        if bendPart is not None:
            parts.append((bendPart, bendPlanes))
        if rest is None:
            return parts
        size = self.size
        previous = flangePlanes
        leg.upperBend = None
        own = self._upperSegments(leg)
        for number, segment in enumerate(own):
            if segment[0] == "bend":
                boundary = (segment[3], segment[4])     # Where the flat segment ends.
                end = self._upperBendEnd(index, number, gap)
                planes = [end or self._squareEnd(segment[3], leg.alongBend, previous[0])]
                if self.closedUpper and number == 0:
                    planes = [self.cutPlane(index, 0.0)]    # Closed all around the relief.
                    if (end is None and len(own) > 1
                            and self.overlapIndex(overlap) == index):
                        # The overlapping leg of a hat: its bend runs on as far as its wall,
                        # over the other leg's; `_upperSlots` ends it at the rims.
                        ends = [self._squareEnd(segment[3], leg.alongBend, previous[0]),
                                self._squareEnd(own[1][1], leg.alongBend, planes[0])]
                        planes = [max(ends, key=lambda plane: plane[0].dot(leg.alongBend))]
                elif end is None and overlap == "None" and self._mirrored(own, number, index):
                    # Above walls leaning in, the bends bulge towards each other past the
                    # end of their walls.
                    planes.append(self.cutPlane(index, gap))
            else:
                boundary = (segment[1], segment[3])     # Where the flat segment starts.
                end = self._segmentEnd(index, number, gap)
                planes = previous if end is None else [end]
            # The next piece ends at the boundary. Only that piece: a rim bent by more than
            # 90 degrees reaches back past it.
            before = rest.common(_halfSpace(boundary[0], boundary[1], size))
            if segment[0] == "bend":
                point, normal = ((leg.tangent, leg.flangeNormal) if number == 0
                                 else own[number - 1][1:3])
                before = before.common(_slabBox(point, normal, self.thk, size))
            else:
                before = before.common(self._bendDisc(leg, own[number - 1][1],
                                                      own[number - 1][2]))
            after = rest.cut(before) if before.Faces else rest
            if before.Faces:
                if number == 1:
                    leg.upperBend = len(parts)      # The first further bend (`_legSolid`).
                parts.append((before, previous))
            rest = after
            previous = planes
            if not rest.Faces:
                rest = None
                break
        if rest is not None:
            parts.append((rest, previous))
        return parts

    def miterPlane(self):
        """The plane the two bends meet on: (point, normal).

        Through the corner point, perpendicular to the flat face, splitting the angle
        between the two bend lines in half. The normal points from leg 1 to leg 2.
        """
        return self.cornerPoint, self._miterNormal

    def cutPlane(self, index, gap):
        """The plane the bend of leg `index` (0 or 1) is cut at: (point, normal), the
        normal pointing away from the leg. Parallel to the miter plane, `gap` / 2 back on
        the leg's side."""
        planePoint, planeNormal = self.miterPlane()
        if index == 1:
            planeNormal = -planeNormal
        return planePoint - planeNormal * (gap / 2.0), planeNormal

    def _legSolid(self, index, gap, overlap="None", bend=None, upperBend=None):
        """Bend + flange of leg `index` from its clean section on, continued towards and
        past the corner and cut at its planes: each piece of the section
        (`_legParts`: bend, flange, and further bends and flat segments such as a hat's
        rim) at its own. `bend`, `upperBend`: the solids of the bend and of the first further
        bend, already made (`_reliefBend`)."""
        leg = self.legs[index]
        pieces = self._legParts(index, gap, overlap)
        # Long enough for the whole cross section to pass every plane that limits it.
        length = self.thk
        for _part, planes in pieces:
            for planePoint, planeNormal in planes:
                rate = leg.alongBend.dot(planeNormal)
                if rate > 1e-6:
                    length = max(length, max(-(point - planePoint).dot(planeNormal) / rate
                                             for point in _outline(leg.profile)) + self.thk)
        if leg.slope is not None and leg.slope["rate"] != 0:
            last, planes = pieces[-1]
            pieces[-1] = last, planes + [(leg.slope["point"], leg.slope["normal"])]
        parts = []
        for number, (part, planes) in enumerate(pieces):
            made = bend if number == 0 else upperBend if number == leg.upperBend else None
            if made is not None:
                parts += made
                continue
            solid = part.extrude(leg.alongBend * length)
            bound = solid.BoundBox
            for planePoint, planeNormal in planes:
                size = bound.DiagonalLength + (bound.Center - planePoint).Length
                solid = solid.common(_halfSpace(planePoint, planeNormal, size))
            if leg.step is not None and part is pieces[-1][0] and solid.Solids:
                solid = self._cutStep(leg, solid)
            if solid.Solids:
                parts.append(solid)
        if not parts:
            raise _cornerError("Could not extend the bend up to the corner")
        return parts[0] if len(parts) == 1 else _removeSplitter(self._fuse(parts[0], parts[1:]))

    def _tabPocket(self, index, missing, count=3):
        """Whether `missing`, an opening in leg `index`, was left by an old weld tab of the
        other leg that ran into this one's bend: part of its wall lies on the other leg's
        bend cylinder, which no hole of the leg's own has."""
        other = self.legs[1 - index]
        axis = _unit(other.cyl.Surface.Axis)
        if abs(axis.dot(self.legs[index].alongBend)) > 1 - 1e-6:
            return False
        for face in missing.Faces:
            u1, u2, v1, v2 = face.ParameterRange
            points = []
            for step in range(count * count):
                u = u1 + (u2 - u1) * (step % count + 0.5) / count
                v = v1 + (v2 - v1) * (step // count + 0.5) / count
                if face.isPartOfDomain(u, v):
                    points.append(face.valueAt(u, v) - other.cyl.Surface.Center)
            distances = [(point - axis * point.dot(axis)).Length for point in points]
            if len(points) > 1 and any(
                    all(abs(distance - radius) < _CORNER_TOL for distance in distances)
                    for radius in (other.innerRadius, other.innerRadius + self.thk)):
                return True
        return False

    def _keepHoles(self, index, solid, overlap):
        """`solid` (leg `index` rebuilt, `_legSolid`) with the holes of the original leg:
        openings within the sheet, with material all around. Openings that reach an edge
        of the leg, the flat face or (at gap 0) the miter are damage or an old relief, and so
        are the pockets old weld tabs left (`_tabPocket`)."""
        leg = self.legs[index]
        start = self.cornerPoint - leg.alongBend * leg.clean
        end = self._freeEnd(leg, leg.profile, leg.clean)
        starts = [edge for edge in leg.profile.Edges if isinstance(edge.Curve, Part.Line)
                  and abs(edge.Length - self.thk) < _CORNER_TOL * 10
                  and edge.distToShape(Part.Vertex(start))[0] < _CORNER_TOL * 10]
        if end is None or not starts:
            return solid
        # The leg carried on past everything that is replaced; where the original is
        # missing in it are the holes and the damage.
        length = max((point - start).dot(leg.alongBend)
                     for shape in (solid, self._legShape(leg) or self.shape)
                     for point in _outline(shape)) + self.thk
        whole = leg.profile.extrude(leg.alongBend * length)
        if leg.slope is not None:
            bound = whole.BoundBox
            whole = whole.common(_halfSpace(
                leg.slope["point"], leg.slope["normal"],
                bound.DiagonalLength + (bound.Center - leg.slope["point"]).Length))
        if leg.step is not None:
            whole = self._cutStep(leg, whole)
        borders = [edge.extrude(leg.alongBend * length) for edge in starts + [end[0]]]
        holes = []
        for missing in whole.cut(self.shape).Solids:
            if (missing.Volume < (self.thk * 0.05) ** 3
                    or max((point - start).dot(leg.alongBend)
                           for point in _outline(missing)) > length - _CORNER_TOL * 10
                    or any(missing.distToShape(border)[0] < _CORNER_TOL * 10
                           for border in borders)
                    or (leg.slope is not None and max(
                        (point - leg.slope["point"]).dot(leg.slope["normal"])
                        for point in _outline(missing)) > -_CORNER_TOL * 10)
                    or self._tabPocket(index, missing)):
                continue
            holes.append(missing)
        if holes:
            closed = self._legSolid(index, 0.0, overlap)
            holes = [hole for hole in holes
                     if hole.cut(closed).Volume < hole.Volume * 1e-6]
        if not holes:
            return solid
        result = solid.cut(holes)
        if not result.isValid() or not result.Solids:
            raise _cornerError("Could not keep a hole in the wall next to the corner")
        return result

    def build(self, gap=0.0, overlap="None", closed=False):
        """Close the corner: both legs continued towards the corner and cut there
        (`legPlanes`), and the flat face filled up to the corner.

        The flanges are cut square (perpendicular to the sheet, like any cut in the flat
        pattern), parallel to the line where they meet. `overlap` "None": an open corner,
        both flanges `gap` / 2 from the plane between them (touching along a line at gap 0).
        "Left" / "Right": that flange (seen from outside the corner, flat face down) runs
        up to the other's outer surface and covers its edge; the other stops `gap` short
        of its inner surface. The bends meet on the plane between the bend lines, `gap`
        apart. Everything beyond the clean sections (old reliefs, weld tabs, the original
        corner) is replaced. The flat face is not cut. `closed`: the bends carried on until
        they meet (`buildRelieved` without its relief).
        """
        gap = max(gap, 0.0)
        self.closed = closed
        self.gap = gap
        self.overlap = overlap
        self.mitered = True
        for leg in self.legs:
            if leg.profile is None:
                self._findClean(leg)
        self._seam()
        self._clearCut(gap, overlap)
        if self._coverLegs(gap, overlap) and not self.inside:
            self._clearCut(gap, overlap)
        legSolids = [self._keepHoles(index, self._legSolid(index, gap, overlap), overlap)
                     for index in range(2)]
        for number, (leg, solid) in enumerate(zip(self.legs, legSolids), 1):
            _debugShow(leg.profile, "Leg%d_Section" % number)
            _debugShow(solid, "Leg%d" % number)
        # Big enough to hold both legs; the corner region's sides are skewed on non square
        # corners, hence the margin.
        size = 2.0 * max(solid.BoundBox.DiagonalLength
                         + (solid.BoundBox.Center - self.cornerPoint).Length
                         for solid in legSolids)
        region = self._cornerRegion(size=size)
        flat = self._flatFill(size)
        _debugShow(flat, "Flat")
        if _debugEnabled():
            _debugShow(self.shape.common(region), "ReplacedMaterial")
        kept = self._without(region)
        result = self._refined(self._fuse(kept, legSolids + flat.Solids))
        _debugShow(result, "Result")
        self.built = self._mainSolid(result)
        return self.built

    # ---- Further bends beyond the rims -------------------------------------------------------

    def separate(self):
        """Take off what is bent on beyond the rims of a hat or box profile (its rims bent
        once more, ...): that is a corner of its own, which mitering this one leaves alone.

        Returns (corner, rest): this corner on the part whose rims end where that other
        corner begins, and the solids taken off, for `rejoin`; (self, None) if there is
        nothing beyond the rims. The rims are rebuilt as far as the gap between them is
        straight: up to the next bend, or up to a relief of the corner there."""
        if self.single:
            return self, None
        tools = []
        rims = []
        for leg in self.legs:
            if leg.profile is None:
                self._findClean(leg)
        for index, leg in enumerate(self.legs):
            segments = self._upperSegments(leg)
            if len(segments) < 4:
                continue
            _, start, normal, direction = segments[1]
            width = (segments[2][3] - start).dot(direction)
            limit = self._rimLimit(leg, start, normal, direction, width)
            rims.append((start, normal, direction, limit, width))
            # The section beyond the outer half of the rim, and that half from the limit on.
            slab = _slabBox(start, normal, self.thk, self.size)
            half = leg.profile.common(slab).common(
                _halfSpace(start + direction * width, direction, self.size)).cut(
                _halfSpace(start + direction * (width / 2.0), direction, self.size))
            origin = Part.Vertex(self.cornerPoint - leg.alongBend * leg.clean)
            beyond = [face for face in leg.profile.cut(half).Faces
                      if face.distToShape(origin)[0] > _CORNER_TOL * 10]
            if limit < width - _CORNER_TOL:
                beyond += half.cut(_halfSpace(start + direction * limit, direction,
                                              self.size)).Faces
            if not beyond:
                continue
            ends = [self._segmentEnd(k, 1, 0.0) or self.cutPlane(k, 0.0) for k in (0, 1)]
            end, other = ends[index], ends[1 - index]
            cuts = [end]
            between = end[1] - other[1]
            if (end[1] + other[1]).Length > 1e-6 and between.Length > 1e-6:
                # Sloping rims: the two ends are not one plane and both legs' tools would
                # take what lies before both. It is split evenly between them.
                level = end[0].dot(end[1]) - other[0].dot(other[1])
                cuts.append((between * (level / between.Length ** 2), between))
            for face in beyond:
                face.translate(leg.alongBend * (leg.clean - leg.far))
                tool = face.extrude(leg.alongBend * (leg.far + self.size))
                for point, normal in cuts:
                    tool = tool.common(_halfSpace(point, normal, self.size * 4.0))
                tools.append(tool)
        if not tools:
            return self, None
        points = [Part.Vertex(self.cornerPoint - leg.alongBend * leg.clean) for leg in self.legs]
        pieces = self.shape.cut(tools).Solids
        own = [piece for piece in pieces
               if all(piece.distToShape(point)[0] < _CORNER_TOL * 10 for point in points)]
        rest = [piece for piece in pieces if not any(piece is one for one in own)]
        rest += [solid for tool in tools for solid in self.shape.common(tool).Solids]
        volume = sum(piece.Volume for piece in own + rest)
        if len(own) != 1 or abs(volume - self.shape.Volume) > self.shape.Volume * 1e-6:
            raise _cornerError("Could not separate the bends beyond the rims")
        edges = []
        for leg in self.legs:
            ends = [vertex.Point for vertex in leg.edge.Vertexes]
            edges += [edge for edge in own[0].Edges if len(edge.Vertexes) == 2 and all(
                min((vertex.Point - end).Length for vertex in edge.Vertexes) < _CORNER_TOL
                for end in ends)][:1]
        if len(edges) != 2:
            raise _cornerError("Could not separate the bends beyond the rims")
        corner = SMCorner(own[0], *edges, allowTilted=True, refine=self.refine)
        if len(rims) == 2:
            corner.rims = rims
        return corner, rest

    def _rimLimit(self, leg, start, normal, direction, width):
        """How far the end of the rim of `leg` at the corner is straight, from the rim's
        `start` line on, up to its `width`; half the width if it is nowhere."""
        middle = start + normal * (self.thk / 2.0)
        sheet = self._midSection(middle, normal, self.size)
        # On the clean section.
        middle += leg.alongBend * ((self.cornerPoint - middle).dot(leg.alongBend) - leg.clean)

        def end(across):
            """Where the rim ends towards the corner."""
            point = middle + direction * across
            ray = Part.makeLine(point, point + leg.alongBend * self.size)
            for edge in sheet.common(ray).Edges:
                ends = sorted((vertex.Point for vertex in edge.Vertexes),
                              key=lambda position: (position - point).Length)
                if (ends[0] - point).Length < _CORNER_TOL:
                    return ends[-1]
            return None

        samples = 24
        run = _straightRun([end(width * (number + 0.5) / samples) for number in range(samples)])
        if run is None:
            return width / 2.0
        first, along = run
        along = _unit(along)

        def straight(across):
            found = end(across)
            return (found is not None
                    and (found - first).cross(along).Length < _CORNER_TOL * 10)

        if straight(width - _CORNER_TOL * 10):
            return width
        low = (first + run[1] - middle).dot(direction)
        high = min(low + width / samples, width)
        for _ in range(12):
            probe = (low + high) / 2.0
            low, high = (probe, high) if straight(probe) else (low, probe)
        return low

    def rejoin(self, result, rest, others):
        """`result` (this corner mitered) with the solids `separate` took off, less this
        corner's relief in the rims and what a wider gap between the rims leaves standing
        between its end and a relief of the corner beyond them."""
        kept = []
        rest = [solid for solid in rest if solid.Volume > (self.thk * 0.01) ** 3]
        for index, (start, normal, direction, limit, width) in enumerate(self.rims):
            if limit > width - _CORNER_TOL * 10:
                continue
            end = self._segmentEnd(index, 1, self.gap)
            if end is None:
                continue
            strip = _slabBox(start, normal, self.thk, self.size).common(
                _halfSpace(start + direction * width, direction, self.size))
            past = strip.cut(_halfSpace(end[0], end[1], self.size))
            other = self.miterPlane()
            side = 1 if self.legs[index].alongBend.dot(other[1]) > 0 else -1
            past = past.common(_halfSpace(other[0], other[1] * side, self.size))
            for number, solid in enumerate(rest):
                # Not where the rims are joined at the next bend.
                teeth = [tooth for tooth in solid.common(past).Solids
                         if max((point - start).dot(direction) for point in _outline(tooth))
                         < width - _CORNER_TOL * 10
                         or max((point - other[0]).dot(other[1] * side)
                                for point in _outline(tooth)) < -_CORNER_TOL * 10]
                if teeth:
                    rest[number] = solid.cut(teeth)
        for solid in rest:
            for tool in self.rimTools:
                if solid.common(tool).Volume > _CORNER_TOL ** 3:
                    solid = solid.cut(tool)
            kept += solid.Solids
        return self._mainSolid(self._refined(self._fuse(result, kept)), others)

    # ---- Relief drawn into the corner before bending ------------------------------------

    def buildRelieved(self, gap, overlap, relief, size, ratio, kfactor, sketch=None,
                      offset=None, base=True, upper=None):
        """The corner mitered as by `build`, with the relief (any type but Weld) in it and
        closed all around the relief: the bends run on until they meet at the miter plane;
        only the relief is open, and the gap between the flanges.

        The relief is not cut from the bent corner. Each bend is drawn in the flat pattern
        with the relief already cut out and bent once (`_reliefBend`); the flat face and
        the flanges are cut while they are still separate flat pieces. The bends are then
        trimmed at the miter plane, in 3D: in the flat pattern the seam is a curve that is
        a different one at each depth of the sheet.

        `upper`: the upper corner of a hat or box profile (`otherCorner`), which gets the
        relief the same way: its bends meet at the miter plane, too, the gap between the rims
        stays open. `base`
        False: the relief goes to the upper corner only."""
        gap = max(gap, 0.0)
        self.gap = gap
        self.overlap = overlap
        self.mitered = True
        self.closed = base
        self.closedUpper = upper is not None
        if upper is not None:
            upper.closed = True
        for leg in self.legs:
            if leg.profile is None:
                self._findClean(leg)
        self._seam()
        options = (relief, size, ratio, kfactor, sketch, offset)
        targets = [target for target in (self if base else None, upper) if target is not None]
        cuts = [target._bendCuts(*options) for target in targets]
        self._clearCut(gap, overlap)
        for index, leg in enumerate(self.legs):
            # The clean sections lie beyond the relief, so all of it is drawn.
            need = self.thk * 0.1 + max(
                [0.0] + [(self.cornerPoint - point).dot(leg.alongBend)
                         for target, cut in zip(targets, cuts)
                         for shape in (cut[index], target._reachOnLeg(index, *options))
                         for point in _outline(shape)])
            if need > leg.far - self.thk * 0.01:
                # The relief takes the whole width of the part: nothing to draw it into.
                result = self.build(gap, overlap, closed=base)
                for target in targets:
                    if target is not self:
                        target = self.upperCorner(result)
                    if target is not None:
                        result = target.cutRelief(result, *options)
                return result
            if need > leg.clean:
                self._moveClean(leg, need)
        if self._coverLegs(gap, overlap) and not self.inside:
            self._clearCut(gap, overlap)
        flatTools = []
        legTools = [[], []]
        for target in targets:
            flats, flanges = target._flatReliefTools(*options)
            if target is self:
                flatTools = flats
            else:
                legTools = [tools + flats for tools in legTools]    # The rims.
                self.rimTools = flats
            legTools = [tools + own for tools, own in zip(legTools, flanges)]
        made = []
        for index, leg in enumerate(self.legs):
            bends = {}
            pieces = self._legParts(index, gap, overlap)
            for target, cut in zip(targets, cuts):
                if target is self:
                    bends["bend"] = self._reliefBend(index, [cut[index]], kfactor, leg.clean,
                                                     pieces[0][1])
                elif leg.upperBend is not None:
                    clean = leg.clean + (target.cornerPoint
                                         - self.cornerPoint).dot(leg.alongBend)
                    opening, trim = self._wallOpening(index, target, cut[index], kfactor, gap,
                                                      overlap)
                    bends["upperBend"] = target._reliefBend(
                        index, [cut[index]] + opening, kfactor, clean,
                        pieces[leg.upperBend][1],
                        slots=self._upperSlots(index, target, cut[index], kfactor, gap, trim))
            made.append(bends)
        return self._assemble(made, flatTools, legTools)

    def _assemble(self, bends, flatTools, legTools):
        """The mitered part from its legs, with the bends that are already made (`bends`: per
        leg the options of `_legSolid`), the flat face without `flatTools` and each leg
        without its `legTools`."""
        gap, overlap = self.gap, self.overlap
        legSolids = []
        for index in range(2):
            solid = self._legSolid(index, gap, overlap, **bends[index])
            solid = self._keepHoles(index, solid, overlap)
            if legTools[index]:
                solid = self._cutChecked(solid, legTools[index])
            _debugShow(solid, "Leg%d" % (index + 1))
            legSolids.append(solid)
        extent = 2.0 * max(solid.BoundBox.DiagonalLength
                           + (solid.BoundBox.Center - self.cornerPoint).Length
                           for solid in legSolids)
        flat = self._flatFill(extent)
        kept = self._without(self._cornerRegion(size=extent))
        for tool in flatTools:
            kept = self._cutChecked(kept, [tool])
            if flat.Solids:
                flat = Part.makeCompound(flat.cut(tool).Solids)     # Can be nothing.
        _debugShow(flat, "Flat")
        result = self._refined(self._fuse(kept, legSolids + flat.Solids))
        _debugShow(result, "Result")
        self.built = self._mainSolid(result)
        return self.built

    def buildWelded(self, gap, overlap, kfactor, diameter):
        """The corner mitered as by `build` and welded (`weld`), with the upper corner of a hat
        or box profile. Not welded onto the bent corner: each bend is drawn flat with its weld
        tab and without its weld hole, from the clean section to the tab's edge, bent once and
        joined with the flat pieces."""
        shape = self.build(gap, overlap)        # Where rims and walls end is measured on it.
        self._findWallEnds()
        targets = [(self, "bend", max(diameter, 0.0) / 2.0)]
        upper = self.upperCorner(shape)
        if upper is not None:
            radius = upper.rimHole(diameter)
            if radius is not None:
                targets.append((upper, "upperBend", radius))
        for target, _, radius in targets:
            target._findHoleOnly(radius)
            for index, leg in enumerate(self.legs):
                # The clean sections lie behind the tab: behind the rim's end, the wall's end
                # and the hole.
                points = [] if target.rimStarts is None else [target.rimStarts[index]]
                with target._inPlane(index):
                    points += target._weldPoints(index, kfactor)
                    if radius > 0 and (target.holeOnly[index]
                                       or target.weldReach(index) > _CORNER_TOL):
                        points += _outline(target.weldHole(index, radius, kfactor))
                need = max((self.cornerPoint - point).dot(leg.alongBend)
                           for point in points) + self.thk * 0.1
                if need > leg.far - self.thk * 0.01:
                    raise _cornerError("The weld is too large for this bend")
                if need > leg.clean:
                    self._moveClean(leg, need)
        bends, flatTools, legTools = [{}, {}], [], [[], []]
        for target, name, radius in targets:
            for index, leg in enumerate(self.legs):
                clean = leg.clean + (target.cornerPoint - self.cornerPoint).dot(leg.alongBend)
                with target._inPlane(index):
                    bend = target._weldBend(index, kfactor, radius, clean=clean)[0]
                if bend is not None:
                    _debugShow(bend, "Weld%d" % (index + 1))
                    bends[index][name] = bend.Solids
            if target is self and not any(bends):
                raise _cornerError("Nothing to weld: the miter gap is so large that both walls "
                                   "end before the corner")
            if radius > 0 and any(name in own for own in bends):
                flats, flanges = target.reliefTools("Weld", radius * 2.0, 1.0, kfactor,
                                                    flatOnly=True)
                if target is self:
                    flatTools = flats
                else:
                    legTools = [tools + flats for tools in legTools]    # The rims.
                    self.rimTools = flats
                legTools = [tools + own for tools, own in zip(legTools, flanges)]
        return self._assemble(bends, flatTools, legTools)

    def upperCorner(self, shape):
        """The upper corner (`otherCorner`) of this mitered base corner, on `shape`, with the
        same gap and overlap; None if there is none."""
        upper = self.otherCorner(shape)
        if upper is None:
            return None
        # Its flanges are cut up to the same miter. Seen with the rims down, left and right are
        # swapped on a box; on a hat not, as its rims' corner is an inside one, which is
        # looked at from the other side.
        upper.ofMiter = True
        upper.gap = self.gap
        upper.overlap = self.overlap
        if not upper.inside:
            upper.overlap = {"Left": "Right", "Right": "Left"}.get(self.overlap, "None")
        return upper

    def _reachOnLeg(self, index, relief, size, ratio, kfactor, sketch, offset):
        """What the relief takes from leg `index` in the flat pattern, bend and flange."""
        with self._inPlane(index):
            face = self.reliefFaces(relief, size, ratio, kfactor, sketch, offset)[index]
        leg = self.legs[index]
        return face.common(self._legRect(leg, -self.size, self.size, 0.0, self.size))

    def _bendCuts(self, relief, size, ratio, kfactor, sketch, offset):
        """What the relief takes from each bend, in the flat pattern: [shape for leg 1,
        shape for leg 2], from the bend line to the end of the bend."""
        cuts = []
        for index, leg in enumerate(self.legs):
            with self._inPlane(index):
                face = self.reliefFaces(relief, size, ratio, kfactor, sketch, offset)[index]
                if self.inside and relief in ("Square", "Square-Scaled"):
                    bounds = self._squareBounds(leg, relief, size, ratio, kfactor,
                                                self.reliefCenter(kfactor))
                    if bounds[2] >= 0:
                        # It does not reach the flat face: up to the miter, as on outside
                        # corners. Its own side would end next to the seam in a thin strip.
                        face = self._legRect(leg, -self.size, *bounds[1:])
                cuts.append(face.common(self._legRect(
                    leg, -self.size, self.size, 0.0, self.developedLength(leg, kfactor))))
        if not self.closed and not self.inside:
            return cuts     # The bends do not meet.
        return self._matchCuts(cuts, kfactor)

    def _seamOffset(self, leg, angle, radius):
        """How far past the corner point (along its bend line) the surface of the bend of
        `leg` with `radius` meets the miter plane, `angle` into the bend."""
        index = self.legs.index(leg)
        normal = self.cutPlane(index, 0.0)[1]
        return (-leg.towardBend.dot(normal) / leg.alongBend.dot(normal)
                * radius * math.sin(angle))

    def _matchCuts(self, cuts, kfactor):
        """`cuts` (`_bendCuts`) made to end at the same place on the seam. Bends of
        different angles have the relief at slightly different places, so its two halves
        would leave a small step where they meet. Near the seam both get what either cuts;
        further on it runs out to the bend's own outline. Large differences are left: a
        step then belongs to the relief."""
        legs = self.legs
        if abs(legs[0].innerRadius - legs[1].innerRadius) > _CORNER_TOL:
            return cuts
        point, normal = self.miterPlane()
        mirrored = [cut.mirror(point, normal) for cut in (cuts[1], cuts[0])]
        neutral = legs[0].innerRadius + kfactor * self.thk
        least = (self.thk * 1e-3) ** 2
        result = []
        for leg, cut, other in zip(legs, cuts, mirrored):
            # The band of the flat pattern the seam runs through, from the bend's inner to
            # its outer surface; `border`: its side on the bend.
            sides = ([], [])
            for step in range(33):
                angle = min(l.bendAngle for l in legs) * step / 32.0
                offsets = sorted(self._seamOffset(leg, angle, radius) for radius in
                                 (leg.innerRadius, leg.innerRadius + self.thk))
                for side, offset in zip(sides, (offsets[0] - self.thk * 0.05,
                                                offsets[1] + self.thk * 0.2)):
                    side.append(self.cornerPoint + leg.alongBend * offset
                                + leg.towardBend * (angle * neutral))
            border = sides[0]
            near = _polygonFace(border + sides[1][::-1])
            line = Part.makePolygon(border)
            for part in other.cut(cut).common(near).Faces:
                if part.Area < least:
                    continue
                ends = [vertex.Point for vertex in part.Vertexes
                        if vertex.distToShape(line)[0] < _CORNER_TOL]
                if len(ends) < 2:
                    # Past the seam at some depths only: ends within the band.
                    if part.BoundBox.DiagonalLength < self.thk * 0.8:
                        cut = cut.fuse(part).removeSplitter()
                    continue
                ends = max(((first, second) for first in ends for second in ends),
                           key=lambda pair: (pair[0] - pair[1]).Length)
                if (ends[0] - ends[1]).Length > self.thk * 0.4:
                    continue
                ends = sorted(ends, key=lambda end: Part.Vertex(end).distToShape(cut)[0])
                own, far = ends
                step = (far - own).Length
                samples = [sample for wire in cut.Wires for edge in wire.Edges
                           for sample in edge.discretize(100)
                           if not near.isInside(sample, _CORNER_TOL, True)]
                if step < _CORNER_TOL or not samples:
                    continue
                reach = max(4.0 * step, self.thk * 0.3)
                run = min(samples, key=lambda sample: abs((sample - own).Length - reach))
                cut = cut.fuse([part, _polygonFace([own, far, run])]).removeSplitter()
            result.append(cut)
        return result

    @staticmethod
    def _planeOnBend(leg, corner, plane, angle, thk):
        """How far past `corner` (along its bend line) the bend of `leg` reaches up to `plane`
        (point, normal), `angle` into the bend: [at its inner, at its outer surface]."""
        center = leg.cyl.Surface.Center
        radial = corner - center
        radial = radial - leg.alongBend * radial.dot(leg.alongBend)
        onAxis = corner - radial
        radial = _unit(radial) * math.cos(angle) + leg.towardBend * math.sin(angle)
        rate = leg.alongBend.dot(plane[1])
        return [(plane[0] - onAxis - radial * radius).dot(plane[1]) / rate
                for radius in (leg.innerRadius, leg.innerRadius + thk)]

    def _wallOpening(self, index, upper, cut, kfactor, gap, overlap):
        """Hat profiles: the gap between the walls runs on through the upper bends up to the
        relief (`cut`, `_bendCuts`); else the bend of leg `index` would hang over past the end
        of its wall. Returns what it takes from the bend in the flat pattern, [face], and
        whether the bend must still be trimmed at the gap in 3D (`_upperSlots`). Its edge is one
        straight line without a step: from where the wall ends straight on into the relief or,
        if the relief ends before that, tangent to it. Where walls lean in, the bends bulge into
        the gap just above them: the edge leans back as much, so no sliver is left to trim. []
        on a box: its bends stay closed."""
        own = self._upperSegments(self.legs[index])
        trim = (gap > 0 and overlap == "None" and upper.inside and bool(own)
                and self._mirrored(own, 0, index))
        if not upper.inside or not own:
            return [], trim
        leg = upper.legs[index]
        origin = upper.cornerPoint
        wallEnd = self._squareEnd(own[0][3], leg.alongBend,
                                  self.legPlanes(index, gap, overlap)[1][0])[0]
        end = (wallEnd - origin).dot(leg.alongBend)
        width = upper.developedLength(leg, kfactor)

        def flat(along, across):
            return origin + leg.alongBend * along + leg.towardBend * across
        with upper._inPlane(index):
            center = upper.reliefCenter(kfactor) - origin
        middle = center.dot(leg.towardBend)
        touch = None        # Where the line touches the relief: the least slope.
        for edge in cut.Edges:
            points = edge.discretize(100)
            if isinstance(edge.Curve, Part.Circle):
                # The exact tangent points, if they are on this arc.
                start, toCenter = flat(end, width), edge.Curve.Center - flat(end, width)
                radius, distance = edge.Curve.Radius, toCenter.Length
                if distance > radius:
                    turn = math.degrees(math.asin(radius / distance))
                    for sign in (-1, 1):
                        ray = FreeCAD.Rotation(edge.Curve.Axis, sign * turn).multVec(
                            _unit(toCenter))
                        point = start + ray * math.sqrt(distance ** 2 - radius ** 2)
                        if edge.distToShape(Part.Vertex(point))[0] < _CORNER_TOL:
                            points.insert(0, point)
            for point in points:
                along = (point - origin).dot(leg.alongBend)
                across = (point - origin).dot(leg.towardBend)
                if across < width - self.thk * 1e-3:
                    slope = (along - end) / (width - across)
                    if touch is None or slope < touch[0] - 1e-6:
                        touch = slope, along, across
        if touch is None:
            return [], trim
        if touch[0] <= 1e-6:
            corners = [(end, width), (end, middle)]
            if trim:
                neutral = width / leg.bendAngle
                backs = [(width - middle) * step / 100.0 for step in range(1, 101)]
                lean = 1.02 * min((min(self._planeOnBend(
                    leg, origin, self.cutPlane(index, gap), (width - back) / neutral,
                    self.thk)) - end) / back for back in backs)
                if lean < -1e-6:
                    inside = [(end + lean * back, width - back) for back in backs
                              if cut.distToShape(Part.Vertex(flat(
                                  end + lean * back, width - back)))[0] < _CORNER_TOL]
                    if inside:      # Else it would miss the relief.
                        trim = False
                        corners = [(end, width), inside[len(inside) // 2],
                                   (center.dot(leg.alongBend), middle)]
        else:
            corners = [(end, width), touch[1:], (center.dot(leg.alongBend), middle)]
        corners += [(self.size, middle), (self.size, width)]
        return [_polygonFace([flat(*corner) for corner in corners])], trim

    def _upperSlots(self, index, upper, cut, kfactor, gap, trim):
        """Hat profiles: the gap between the rims runs on through the upper bends up to the
        relief (`cut`, `_bendCuts`). What it takes from the upper bend of leg `index`, as
        solids: beyond the end of its rim, up to the middle of the bend, or as far as that cut
        stays within the relief (past sloping rims it can leave it again on the far side, which
        would notch the bend). From the middle on `_wallOpening` opens it; with `trim` the bend
        is also cut there at the gap, as in the plain miter (`_legParts`): where walls lean in
        the bends bulge towards each other. None on a box: its bends stay closed."""
        leg = upper.legs[index]
        own = self._upperSegments(self.legs[index])
        if not upper.inside or not own:
            return []
        half = leg.bendAngle / 2.0
        center = leg.cyl.Surface.Center
        radial = upper.cornerPoint - center
        radial = _unit(radial - leg.alongBend * radial.dot(leg.alongBend))

        def past(angle, side):
            """What lies past (1) or before (-1) `angle` in the bend."""
            across = leg.towardBend * math.cos(angle) - radial * math.sin(angle)
            return _halfSpace(center, across * -side, self.size)

        def beyond(plane, part):
            return _halfSpace(plane[0], -plane[1], self.size).common(part)
        slots = []
        if trim:
            slots.append(beyond(self.cutPlane(index, gap), past(half, 1)))
        if self.overlapIndex(self.overlap) == index:
            # Only on the side of its wall it runs on over the other leg's (`_legParts`).
            slots.append(beyond(self.cutPlane(index, 0.0), past(half, -1)))
        rimEnd = self._segmentEnd(index, 1, gap) if gap > 0 and len(own) > 1 else None
        if rimEnd is not None:
            neutral = upper.developedLength(leg, kfactor) / leg.bendAngle

            def within(angle):
                return all(cut.distToShape(Part.Vertex(
                    upper.cornerPoint + leg.alongBend * along
                    + leg.towardBend * (angle * neutral)))[0] < _CORNER_TOL
                    for along in self._planeOnBend(leg, upper.cornerPoint, rimEnd, angle,
                                                   self.thk))
            end = next((half * step / 40.0 for step in range(40, 0, -1)
                        if within(half * step / 40.0)), half)
            slots.append(beyond(rimEnd, past(end, -1)))
        return slots

    def _reliefBend(self, index, cuts, kfactor, clean, planes, slots=()):
        """The bend of leg `index` from its clean section (`clean` from the corner point) up
        to `planes` [(point, normal), ...], drawn in the flat pattern without `cuts` and bent,
        and without `slots` (`_upperSlots`); None if the relief does not reach it."""
        leg = self.legs[index]
        # Drawn up to a little past its end, so the relief is open there, not a hole.
        start = self.cornerPoint - leg.alongBend * clean
        across = leg.towardBend * (leg.innerRadius + kfactor * self.thk)
        steps = max(4, int(math.degrees(leg.bendAngle) / 15.0))
        points = []
        for step in range(steps + 1):
            angle = leg.bendAngle * step / steps
            points.append(self.cornerPoint + leg.alongBend
                          * (self._pastEnd(leg, angle, planes) + self.thk * 0.15)
                          + across * angle)
        whole = _polygonFace([start] + points + [start + across * leg.bendAngle])
        flat = whole.cut(cuts)
        if not slots and whole.Area - flat.Area < (self.thk * 1e-3) ** 2:
            return None
        faces = flat.Faces
        if any(len(face.Wires) > 1 for face in faces):
            # A hole within the bend (a sketch): halves without holes bend more precisely.
            middle = cuts[0].CenterOfMass
            middle = (middle - self.cornerPoint).dot(-leg.alongBend)
            faces = [part for bounds in ((-self.size, middle), (middle, self.size))
                     for part in flat.common(self._legRect(
                         leg, *bounds, 0.0, self.developedLength(leg, kfactor))).Faces]
        solids = []
        for face in faces:
            if face.Area < (self.thk * 1e-3) ** 2:
                continue
            with self._inPlane(index):
                solid = self._bendTool(leg, face, kfactor, margin=0.0)
            if abs(solid.Volume / (face.Area * self.thk) * (leg.innerRadius + kfactor * self.thk)
                   / (leg.innerRadius + self.thk / 2.0) - 1.0) > 0.01:
                raise _cornerError("Could not bend the relief")
            for planePoint, planeNormal in planes:
                solid = solid.common(_halfSpace(planePoint, planeNormal, self.size))
            # Crumbs between the relief, the seam and the end of the bend are left out.
            parts = [part for part in solid.Solids if part.Volume > self.thk ** 3 * 0.02]
            if slots:
                # The corners between the relief and the rims' gap stay, also small ones: they
                # belong to the rims.
                parts = [_tolerant(left) for part in parts for left in part.cut(slots).Solids
                         if left.Volume > self.thk ** 3 * 1e-3]
            solids += parts
        return solids

    def _pastEnd(self, leg, angle, planes):
        """How far past the corner point (along its bend line) the bend of `leg` reaches,
        `angle` into the bend, if it is cut at `planes`: at the depth where it is longest."""
        center = leg.cyl.Surface.Center
        radial = self.cornerPoint - center
        radial = radial - leg.alongBend * radial.dot(leg.alongBend)
        onAxis = self.cornerPoint - radial
        radial = _unit(radial) * math.cos(angle) + leg.towardBend * math.sin(angle)
        ends = []
        for point, normal in planes:
            rate = leg.alongBend.dot(normal)
            if rate > 1e-6:
                ends.append(max((point - onAxis - radial * radius).dot(normal) / rate
                                for radius in (leg.innerRadius, leg.innerRadius + self.thk)))
        return min(ends)

    def _flatReliefTools(self, relief, size, ratio, kfactor, sketch, offset):
        """The flat ones of the relief's tools (`reliefTools`): ([for the flat face],
        [[for the flange of leg 1], [for the flange of leg 2]])."""
        return self.reliefTools(relief, size, ratio, kfactor, sketch, offset, flatOnly=True)

    def _fuse(self, base, tools):
        """base.fuse(tools), checked: a fuse can fail (legs touching along a line only: open
        corner, no gap) and it can also leave out a whole piece without an error (two bends
        that cross with an overlap). So the result must hold all the material; otherwise the
        pieces are joined with a fuzzy tolerance or one after the other."""
        def shared(first, second):
            # The common can miss it, too, depending on the order.
            found = [0.0]
            for one, two in ((first, second), (second, first)):
                try:
                    found.append(one.common(two).Volume)
                except Part.OCCError:
                    pass
            return max(found)

        pieces = [base] + list(tools)
        least = sum(piece.Volume for piece in pieces) - sum(
            shared(first, second) for number, first in enumerate(pieces)
            for second in pieces[number + 1:]) - base.Volume * 1e-6

        def good(shape):
            if shape is None or not shape.isValid() or shape.Volume < base.Volume * (1 - 1e-6):
                return False
            # A volume too small can also be an overlap that was not found: look into it.
            return shape.Volume >= least or all(
                shape.isInside(point, _CORNER_TOL, True)
                for piece in tools for point in self._pointsWithin(piece))

        def joined(order, fuzzy=0.0):
            try:
                if order is None:
                    return base.fuse(tools, fuzzy) if fuzzy else base.fuse(tools)
                shape = base
                for tool in order:
                    shape = shape.fuse(tool, fuzzy) if fuzzy else shape.fuse(tool)
                return shape
            except Part.OCCError:
                return None

        for order in (None, tools, tools[::-1]):
            for fuzzy in (0.0, self.thk * 1e-5, self.thk * 1e-4):
                result = joined(order, fuzzy)
                if not good(result):
                    continue
                if fuzzy or all(edge.Length > self.thk * 1e-3 for edge in result.Edges):
                    return result
                # Corners that miss each other by less than anyone cares about.
                closer = joined(order, self.thk * 1e-4)
                if good(closer) and len(closer.Edges) < len(result.Edges):
                    return closer
                return result
        raise _cornerError("Could not join the corner")

    def _pointsWithin(self, shape, count=6):
        """Points all over the inside of `shape`: on lines across it, spread over its faces, in
        the middle of the material."""
        points = []
        for solid in shape.Solids:
            for face in solid.Faces:
                first, last, low, high = face.ParameterRange
                for number in range(count * count):
                    u = first + (last - first) * (number % count + 0.5) / count
                    v = low + (high - low) * (number // count + 0.5) / count
                    if not face.isPartOfDomain(u, v):
                        continue
                    point = face.valueAt(u, v) - face.normalAt(u, v) * (self.thk * 0.05)
                    if solid.isInside(point, _CORNER_TOL, False):
                        points.append(point)
        return points

    # ---- Relief on the mitered corner --------------------------------------------------

    def developedLength(self, leg, kfactor):
        """Length of the bend of `leg` in the flat pattern (on the neutral surface). A
        side edge counts like the bend it meets: the relief is centred as far out from
        one as from the other."""
        if leg.cyl is None:
            leg = self.legs[0]
        self._flange(leg)
        return (leg.innerRadius + kfactor * self.thk) * leg.bendAngle

    def reliefCenter(self, kfactor):
        """Centre of the corner square: where the two bends cross in the flat pattern,
        half of each developed bend length out from both bend lines."""
        leg1, leg2 = self.legs
        half1 = self.developedLength(leg1, kfactor) / 2.0
        half2 = self.developedLength(leg2, kfactor) / 2.0
        cosAngle = leg1.towardBend.dot(leg2.towardBend)
        determinant = 1.0 - cosAngle * cosAngle
        if determinant < 1e-9:
            raise _cornerError("Selected edges are parallel")
        alpha = (half1 - cosAngle * half2) / determinant
        beta = (half2 - cosAngle * half1) / determinant
        return self.cornerPoint + leg1.towardBend * alpha + leg2.towardBend * beta

    def smallestSize(self, relief, kfactor):
        """The smallest absolute size of Circle (radius) and Square: that of the scaled type
        with ratio 1, which just reaches the corner point. A smaller hole lies within the
        crossing of the two bends, where the sheet cannot be bent. 0 for other types."""
        if relief not in ("Circle", "Square"):
            return 0.0
        smallest = 0.0
        for index in range(2):
            with self._inPlane(index):
                center = self.reliefCenter(kfactor) - self.cornerPoint
                if relief == "Circle":
                    smallest = max(smallest, center.Length)
                    continue
                for leg in self.legs:
                    if leg.cyl is not None:
                        half = max(self.developedLength(leg, kfactor) / 2.0,
                                   abs(center.dot(leg.alongBend)))
                        smallest = max(smallest, half * math.sqrt(2.0))
        return smallest

    def checkSize(self, relief, size, kfactor):
        """Raise an error if `size` is too small for this corner (`smallestSize`)."""
        smallest = self.smallestSize(relief, kfactor)
        if size < smallest - 1e-6:
            raise _cornerError("The relief size %.3f mm is too small for this corner: at least "
                               "%.3f mm (the size with ratio 1)"
                               % (size, math.ceil(smallest * 1000.0 - 1e-3) / 1000.0))

    def _legRect(self, leg, sLow, sHigh, wLow, wHigh):
        """Face in the flat face's plane, in the flat pattern coordinates of `leg`: s along
        the bend line from the corner into the leg, w from the bend line towards the
        bend (the bend from 0 to its developed length, then the flange)."""
        along = -leg.alongBend
        across = leg.towardBend
        return _polygonFace([self.cornerPoint + along * s + across * w
                             for s, w in ((sLow, wLow), (sHigh, wLow), (sHigh, wHigh),
                                          (sLow, wHigh))])

    def _squareBounds(self, leg, relief, size, ratio, kfactor, center):
        """(sLow, sHigh, wLow, wHigh) of the square relief on `leg` (`_legRect`
        coordinates). Outside corners: it ends at sHigh along the bend line, at least at
        the corner point, where the bend ends, so no tab is left between the bend's end
        and the cut; towards the corner it runs on up to the miter (sLow far out).
        Inside corners: the rectangle around the corner square's centre (which lies in
        the notch), Square-Scaled being the corner square times `ratio`."""
        developed = self.developedLength(leg, kfactor)
        centerS = (center - self.cornerPoint).dot(-leg.alongBend)
        centerW = (center - self.cornerPoint).dot(leg.towardBend)
        if relief == "Square-Scaled":
            halfAcross = ratio * developed / 2.0
            halfAlong = ratio * abs(centerS)
        else:
            halfAcross = halfAlong = size / math.sqrt(2.0)
        if self.inside:
            sLow = centerS - halfAlong
            if not self.single and centerW - halfAcross < 0:
                # It reaches the flat face, which is cut up to where the other leg's
                # rectangle starts (`_squareFlat`): the bend is cut from there on too.
                other = self.legs[1 - self.legs.index(leg)]
                otherAcross = halfAcross
                if relief == "Square-Scaled":
                    otherAcross = ratio * self.developedLength(other, kfactor) / 2.0
                otherLow = (center - self.cornerPoint).dot(other.towardBend) - otherAcross
                start = otherLow / -leg.alongBend.dot(other.towardBend)
                sLow = min(sLow, start) if start < 0 else start
            return (sLow, centerS + halfAlong,
                    centerW - halfAcross, centerW + halfAcross)
        return (-self.size, max(centerS + halfAlong, 0.0),
                centerW - halfAcross, centerW + halfAcross)

    def _squareFlat(self, relief, size, ratio, kfactor, wedge):
        """What Square and Square-Scaled cut from the flat face: bounded by each leg's cut
        end (the line square to its bend line where its bend cut ends) carried on into the
        flat face, so it meets both bend cuts on the bend lines without a step (on a corner
        that is not square, the legs' own rectangles would leave one). `wedge`: between the
        bend lines (outside corners the flat face, inside corners the notch).
        Square on outside corners: the legs' rectangles within those bounds. Inside
        corners: also bounded by the inner side of both rectangles. None: nothing to cut."""
        center = self.reliefCenter(kfactor)
        big = self.size
        bounds = [self._squareBounds(leg, relief, size, ratio, kfactor, center)
                  for leg in self.legs]
        if self.inside:
            flat = None
            for leg, (_, sHigh, wLow, _) in zip(self.legs, bounds):
                rect = self._legRect(leg, -big, sHigh, wLow, big)
                flat = rect if flat is None else flat.common(rect)
            return flat.cut(wedge)
        if relief == "Square":
            rects = [self._legRect(leg, *bound) for leg, bound in zip(self.legs, bounds)]
            flat = rects[0].fuse(rects[1]).common(wedge)
        else:
            flat = wedge
        for leg, (_, sHigh, _, _) in zip(self.legs, bounds):
            if sHigh > _CORNER_TOL:
                flat = flat.common(self._legRect(leg, -big, sHigh, -big, big))
            elif relief == "Square-Scaled":
                return None
        return flat

    def reliefFaces(self, relief, size, ratio, kfactor, sketch=None, offset=None):
        """The relief in the flat pattern as seen from each leg: [face for leg 1, face for
        leg 2], in the flat face's plane (around the corner point). Not split between the
        legs: each leg is cut up to the miter (`cutRelief`).

        Square: per leg a rectangle around the corner square's centre (`reliefCenter`),
        sides along and across that leg's bend, running on towards the corner up to the
        miter: Square-Scaled is the corner square (both developed bend lengths) times
        `ratio`, so with ratio 1 it is exactly the opening the miter leaves (it cuts
        nothing); Square is size * sqrt(2) wide. Circle:
        `size` radius around the centre (Circle-Scaled: `ratio` times its distance from the
        corner point). Sketch: the sketch's face, moved by `offset`.
        """
        if "Weld" in relief:
            # The weld's hole: a circle around the corner point, `size` (Weld-Scaled:
            # `ratio`) across, and per leg the part up to its tangent line (`weldHole`).
            diameter = ratio if relief == "Weld-Scaled" else size
            if diameter <= 0:
                return None
            if self._view is not None:
                # In one leg's own flat pattern (`_inPlane`): only its hole is meant.
                return [self.weldHole(self._view, diameter / 2.0, kfactor)] * 2
            return [self.weldHole(index, diameter / 2.0, kfactor) for index in range(2)]
        center = self.reliefCenter(kfactor)
        faces = []
        if relief in ("Square", "Square-Scaled"):
            for leg in self.legs:
                # Outside corners: towards the corner it runs on up to the miter (the
                # flange continues past the corner point; cut at the miter in `cutRelief`).
                faces.append(self._legRect(
                    leg, *self._squareBounds(leg, relief, size, ratio, kfactor, center)))
            return faces
        if relief in ("Circle", "Circle-Scaled"):
            radius = size if relief == "Circle" else ratio * (center - self.cornerPoint).Length
            if radius <= 0:
                raise _cornerError("Relief size must be larger than 0")
            shape = Part.Face(Part.Wire(Part.makeCircle(radius, center, self.faceNormal)))
        elif relief == "Sketch":
            if sketch is None:
                raise _cornerError("Sketch object is missing, please select one")
            shape = Part.Face(sketch.Shape.Wires[0])
            if offset is not None:
                shape.translate(offset)
            if abs(abs(shape.normalAt(0, 0).dot(self.faceNormal)) - 1.0) > 1e-6:
                raise _cornerError("The relief sketch must be parallel to the selected face")
            # A sketch beside the face (e.g. on the other side of the sheet, or at its
            # default placement) is moved onto it, along the face normal.
            shape.translate(self.faceNormal
                            * (self.cornerPoint - shape.CenterOfMass).dot(self.faceNormal))
        else:
            raise _cornerError("This relief type is not available")
        return [shape, shape]

    def weld(self, shape, kfactor, radius=0.0):
        """Weld the corner `shape` (mitered by `build`, or as it is), as the original Weld
        relief.

        Each leg gets its own weld tab, drawn in its own flat pattern and bent onto its
        bend beyond the corner point (the tabs may meet or overlap in 3D; each is a
        whole shape in its flat pattern, so the bent shapes stay clean). The tab is the
        triangle from the corner point, across the bend at the corner point (its
        developed length), to the gap point: where the leg's flange ends, at the end of
        the bend (`weldReach`). With `radius` the tab is the triangle without the leg's
        weld hole (`weldHole`): its edge runs from the gap point tangent to the circle of
        that radius around the corner point instead of to the corner point. Tab, bend and
        hole are one shape in the flat pattern (`_weldBend`); it replaces the old bend from
        where that is whole. Miter off: what an old relief took from the flat face at the
        corner is filled, too.

        Inside corners: the tab fills the bend from where it is whole (`_insideReach`)
        back to the corner point: the triangle corner point - bend line point there - top
        of the bend there. With a miter gap the tab runs on into the gap at the bends,
        whole, as on the corner mitered first and welded afterwards (Miter off): trimmed
        at the gap, its edge would not meet the weld hole's circle at the tangent point.
        The gap between the flanges stays open."""
        sheet, others = self._splitSheet(shape)
        self._findWallEnds()
        self._findHoleOnly(radius)
        bends, stubs = [], []
        for index in range(2):
            with self._inPlane(index):
                bend, stub = self._weldBend(index, kfactor, radius)
            if bend is not None:
                _debugShow(bend, "Weld%d" % (index + 1))
                bends.append(bend)
            if stub is not None:
                stubs.append(stub)
        if not bends:
            raise _cornerError("At least 1 gap is needed")
        fill = [] if self.mitered or self.rimStarts is not None else self._flatOpenings(sheet)
        if radius > 0:
            flat, flanges = self.reliefTools("Weld", radius * 2.0, 1.0, kfactor, flatOnly=True)
            for tool in flat + flanges[0] + flanges[1]:
                sheet = self._cutChecked(sheet, [tool])
                fill = [part.cut(tool) for part in fill]
        for stub in stubs:
            sheet = self._cutChecked(sheet, [stub])
        result = self._refined(self._fuse(sheet, bends + [part for part in fill
                                                          if part.Solids]))
        _debugShow(result, "WeldResult")
        return self._mainSolid(result, others)

    def _findWallEnds(self):
        """`wallEnds` of an inside corner with an overlap. One wall runs on past the plane the
        bends meet on (`cover`) and the other stops short of it: each weld tab's edge goes to
        where its wall ends. Otherwise [None, None]: see `_weldPoints`. (Hats: `rimHole`.)"""
        if not self.inside or self.rimStarts is not None:
            return
        self.wallEnds, self.cover = [None, None], None
        ends = [self._wallEnd(index) for index in range(2)]
        if None in ends or abs(ends[0] - ends[1]) < _CORNER_TOL * 10:
            return
        index = min((0, 1), key=lambda number: ends[number])
        atPlane = self._insideReach(self.legs[index], atFlange=True)
        if (self.overlapIndex(self.overlap) == index if self.mitered
                else atPlane is not None and ends[index] < atPlane - _CORNER_TOL * 10):
            self.wallEnds, self.cover = ends, index

    def _findHoleOnly(self, radius):
        """`holeOnly`: outside corners where only one flange runs past the corner point. The
        other leg gets no weld tab, but the weld hole is cut from its bend too, or a tooth is
        left standing in the hole."""
        self.holeOnly = [False, False]
        if self.inside or radius <= 0:
            return
        reaches = []
        for index in range(2):
            with self._inPlane(index):
                self._flange(self.legs[index])
                reaches.append(self.weldReach(index) > _CORNER_TOL)
        if any(reaches):
            self.holeOnly = [not reach for reach in reaches]

    def _weldBend(self, index, kfactor, radius, clean=None):
        """(bend, stub) of leg `index` for `weld`: the bend at the corner with its weld tab
        and without its weld hole, drawn as one shape in the flat pattern and bent, and
        what it replaces: the old bend from where it is whole up to the corner point (None:
        it only adds to it). (None, None): nothing to weld on this leg. `clean`: draw the bend
        from there on (from the corner point; `buildUpperWeld`)."""
        leg = self.legs[index]
        corner = self.cornerPoint
        self._flange(leg)
        reach = self.weldReach(index)
        wallEnd = self.wallEnds[index]
        if reach < _CORNER_TOL and wallEnd is None and not self.holeOnly[index]:
            return None, None
        developed = self.developedLength(leg, kfactor)
        top, gapPoint = self._weldPoints(index, kfactor)
        hole = self.weldHole(index, radius, kfactor) if radius > 0 else None
        start = corner
        if self.rimStarts is not None and (radius <= 0 or not self.inside):
            # Two rims with a gap between them: from the rim's own corner.
            start = self.rimStarts[index]
        # From where on the bend is whole: past the damage and past the hole.
        whole = reach if self.inside else self._outsideDamage(leg, developed, kfactor)
        if wallEnd is not None:
            rimEnd = (0.0 if self.rimStarts is None
                      else (corner - self.rimStarts[index]).dot(leg.alongBend))
            whole = max(whole, wallEnd, rimEnd)
        if hole is not None:
            onBend = hole.common(self._legRect(leg, 0.0, self.size, 0.0, developed))
            whole = max([whole] + [(corner - point).dot(leg.alongBend)
                                   for face in onBend.Faces for point in _outline(face)])
        if self.inside and wallEnd is None and (top - start).Length < _CORNER_TOL * 10:
            return None, None       # The rim ends with its bend: nothing to fill.
        if clean is not None:
            whole = clean
        elif self.inside or whole > _CORNER_TOL:
            # Runs on a little into the whole bend: joined through material, not along a
            # face (which leaves sliver faces).
            whole += self.thk * 0.1
            if whole > leg.far - self.thk * 0.01:
                raise _cornerError("The weld is too large for this bend")
        if whole > _CORNER_TOL:
            line = corner - leg.alongBend * whole
            face = _polygonFace([start, line, line + leg.towardBend * developed, gapPoint])
        else:
            face = _polygonFace([start, top + (start - corner), gapPoint])
            whole = 0.0
        if hole is not None:
            face = face.cut(hole)
            faces = [part for part in face.Faces if part.Area > (self.thk * 1e-3) ** 2]
            if not faces:
                return None, None
            face = max(faces, key=lambda part: part.Area)
        bend = self._bendTool(leg, face, kfactor, margin=0.0)
        stub = None
        if clean is None and wallEnd is not None and (hole is not None or wallEnd < rimEnd):
            # The bend may run on past its rim: all of it.
            stub = self._bendTool(leg, self._legRect(leg, min(wallEnd, 0.0), whole, 0.0,
                                                     developed), kfactor)
        elif clean is None and whole > 0 and hole is not None:
            stub = self._bendTool(leg, self._legRect(leg, 0.0, whole, 0.0, developed), kfactor)
            if self.inside:
                stub = stub.common(_halfSpace(*self.cutPlane(index, 0.0), self.size))
        if clean is None and not self.inside and self.rimStarts is None:
            oldTab = self._oldTab(leg, whole, developed, kfactor)
            stub = stub if oldTab is None else oldTab
        leaning = (self.rimStarts is not None
                   and leg.flangeDir.dot(self.cutPlane(index, 0.0)[1]) < -1e-6)
        if self.inside and self.cover != index and (
                self.cover is not None or leaning
                or (self.mitered and self.gap < _CORNER_TOL)):
            # The two bends meet at the miter plane, past it the tab would come out through the
            # other bend: with an overlap (the overlapping leg's tab runs on past the plane, to
            # the end of its wall); above walls leaning in, where the bends bulge past it;
            # without a gap.
            bend = bend.common(_halfSpace(*self.cutPlane(index, 0.0), self.size))
        return (bend if bend.Solids else None), stub

    def _outsideDamage(self, leg, developed, kfactor):
        """Outside corners: how far from the corner point the bend of `leg` is damaged (an old
        relief or weld hole, a perforation) in the corner as it is; 0 if it is whole up to
        there or mitered. Openings that do not reach the corner's end of the bend do not
        count."""
        if self.mitered or self.rimStarts is not None:
            return 0.0
        # A little thinner than the sheet: no faces on each other.
        bend = self._bendTool(leg, self._legRect(leg, 0.0, leg.far, 0.0, developed), kfactor,
                              margin=-self.thk * 0.01)
        damage = 0.0
        for missing in bend.cut(self.shape).Solids:
            if missing.Volume < (self.thk * 0.01) ** 3:
                continue
            dists = [(self.cornerPoint - point).dot(leg.alongBend)
                     for face in missing.Faces for point in _outline(face)]
            if min(dists) < _CORNER_TOL * 10:
                damage = max(damage, max(dists))
        return damage if damage > _CORNER_TOL * 10 else 0.0

    def _flatOpenings(self, sheet):
        """What is missing in the flat face at the corner point, as after an old relief: solids
        filling it. Not what is open to the outside of the part."""
        if self.tilted:
            return []       # Two flat faces with a gap between them.
        corner = Part.Vertex(self.cornerPoint - self.faceNormal * (self.thk / 2.0))
        largest = self.shape.BoundBox.DiagonalLength * 1.1
        return [missing for missing in self.flatSheet(self.size).cut(sheet).Solids
                if missing.Volume > (self.thk * 0.01) ** 3
                and missing.BoundBox.DiagonalLength < largest
                and missing.distToShape(corner)[0] < _CORNER_TOL * 10]

    def otherCorner(self, shape):
        """The other corner of a hat or box profile, on `shape` (the part, or this corner's
        result so far): for the base corner the upper one, between the upper bends and the
        rims (an inside corner on a hat's rims, an outside corner on a box's), and the
        other way round. The rims may slope (`tilted`) as long as their bend lines meet.
        Its legs' bend edges are looked up on the inner side of the bends. None if there is
        no such corner."""
        if self.single:
            return None
        edges = []
        for leg in self.legs:
            try:
                if leg.profile is None:
                    self._findClean(leg)
                segments = self._upperSegments(leg)
            except SheetMetalTools.SMException:
                return None     # No clean cross section.
            if len(segments) < 2:
                return None
            center, inner = segments[0][1], segments[0][2]
            start = segments[1][1]      # The flat part starts here, on the bend's inner side.
            best = None
            for edge in shape.Edges:
                if len(edge.Vertexes) != 2 or any(
                        (vertex.Point - start).cross(leg.alongBend).Length > _CORNER_TOL * 10
                        for vertex in edge.Vertexes):
                    continue
                faces = shape.ancestorsOfType(edge, Part.Face)
                # The rim's plane: with an overlap a bend can run on past its rim, against the
                # end of the other leg.
                if (not any(isinstance(face.Surface, Part.Plane)
                            and abs(face.Surface.Axis.dot(segments[1][2])) > 1 - 1e-6
                            for face in faces)
                        or not any(isinstance(face.Surface, Part.Cylinder)
                                   and abs(face.Surface.Radius - inner) < _CORNER_TOL * 10
                                   and (face.Surface.Center - center).cross(
                                       leg.alongBend).Length < _CORNER_TOL * 10
                                   for face in faces)):
                    continue
                reach = max(vertex.Point.dot(leg.alongBend) for vertex in edge.Vertexes)
                if best is None or reach > best[0]:
                    best = (reach, edge)
            if best is None:
                return None
            edges.append(best[1])
        try:
            other = SMCorner(shape, *edges, allowTilted=True, refine=self.refine)
        except SheetMetalTools.SMException:
            return None         # The two bend lines do not meet.
        return None if other.single else other

    def isBase(self, other):
        """Whether this is the base corner of a hat or box profile and `other` (its
        `otherCorner`) the upper one: the one with both bend edges on the same face (each
        rim is a face of its own). If that does not tell (e.g. rims already joined): on a
        hat the outside corner, on a box the one with the larger flat faces."""
        if self.tilted != other.tilted:
            return other.tilted
        joined, otherJoined = [corner.legs[0].flat.isSame(corner.legs[1].flat)
                               for corner in (self, other)]
        if joined != otherJoined:
            return joined
        if self.inside != other.inside:
            return other.inside
        area, otherArea = [min(leg.flat.Area for leg in corner.legs)
                           for corner in (self, other)]
        return area >= otherArea * (1 - 1e-6)

    def rimHole(self, diameter):
        """For welding this upper corner of a hat or box profile (`otherCorner` of the base
        corner): finds each rim's own corner (`rimStarts`), where its weld tab starts, and
        returns the weld hole's radius: 0 if the hole lies within the gap between the rims.
        None if the rims end with their bends: nothing to weld."""
        self.rimStarts = []
        for leg in self.legs:
            # The rim's corner: its last point on the bend line, up to the corner point.
            back = min((max(-offset.dot(leg.alongBend), 0.0)
                        for offset in (vertex.Point - self.cornerPoint
                                       for vertex in leg.flat.Vertexes)
                        if offset.cross(leg.alongBend).Length < _CORNER_TOL * 10))
            self.rimStarts.append(self.cornerPoint - leg.alongBend * back)
        backs = [(start - self.cornerPoint).Length for start in self.rimStarts]
        # Found here: they are about both legs in space, not one leg's flat pattern (`_inPlane`).
        ends = self.wallEnds = [self._wallEnd(index) for index in range(2)]
        self.cover = self.overlapIndex(self.overlap) if self.ofMiter else (
            min((0, 1), key=lambda index: ends[index])
            if None not in ends and abs(ends[0] - ends[1]) > _CORNER_TOL * 10 else None)
        if all(abs(back - (self.weldReach(index) if end is None else end)) < _CORNER_TOL * 10
               if self.inside else self.weldReach(index) < _CORNER_TOL * 10
               for index, (back, end) in enumerate(zip(backs, ends))):
            return None
        return 0.0 if diameter / 2.0 <= max(backs) else diameter / 2.0

    def weldRims(self, shape, kfactor, diameter):
        """Weld this upper corner of a hat or box profile as it is (Miter off), as any inside
        or outside corner. Returns None if the rims end with their bends."""
        radius = self.rimHole(diameter)
        return None if radius is None else self.weld(shape, kfactor, radius)

    def _wallEnd(self, index):
        """Inside corners: how far from the corner point (along its bend line, into the leg)
        the wall of leg `index` ends; None on other corners. Mitered: its `endPlane`. As
        it is: measured half way into the sheet, just past the bend."""
        if not self.inside:
            return None
        leg = self.legs[index]
        self._flange(leg)
        start = self._flangeStart(leg)
        if self.ofMiter or self.mitered:
            planePoint, planeNormal = self.endPlane(index, self.gap, self.overlap)
            rate = leg.alongBend.dot(planeNormal)
            return None if rate < 1e-6 else (start - planePoint).dot(planeNormal) / rate
        outNormal = leg.flangeNormal if leg.selectedOuter else -leg.flangeNormal
        probe = (start - outNormal * (self.thk / 2.0) + leg.flangeDir * _CORNER_TOL
                 - leg.alongBend * (start - self.cornerPoint).dot(leg.alongBend))
        line = Part.makeLine(probe + leg.alongBend * self.size,
                             probe - leg.alongBend * self.size)
        # This leg's own piece, where its bend is whole (the line may cross the other leg, too).
        whole = self._insideReach(leg) + self.thk * 0.05
        for edge in line.common(self.shape).Edges:
            end = sorted((probe - vertex.Point).dot(leg.alongBend) for vertex in edge.Vertexes)
            if end[0] < whole < end[-1]:
                return end[0]
        return None

    def _weldPoints(self, index, kfactor):
        """(top, gap point) of the weld tab of leg `index`, in the flat face's plane:
        the end of the bend at the corner point (its developed length across the bend)
        and the gap point, where the flange ends (`weldReach`) at the end of the bend."""
        leg = self.legs[index]
        self._flange(leg)
        reach = self.weldReach(index)
        developed = self.developedLength(leg, kfactor)
        wallEnd = self.wallEnds[index]
        if wallEnd is not None:
            # A hat's rim and wall: the bend's edge is the straight line from where the one ends
            # to where the other does, whichever ends first (with an overlap either can).
            return (self.cornerPoint - leg.alongBend * reach,
                    self.cornerPoint - leg.alongBend * wallEnd + leg.towardBend * developed)
        if self.inside:
            # The tab fills the bend from where it is whole back to the corner point:
            # the triangle corner point - bend line point - top of the bend there.
            start = self.cornerPoint - leg.alongBend * reach
            # The tab's edge ends where the bend ends at the wall: a bend can be cut back
            # further elsewhere (in its middle past 90 degrees, by an old relief), and an edge
            # ending there would leave a tooth on the wall.
            wall = self._insideReach(leg, atFlange=True)
            wall = reach if wall is None else min(wall, reach)
            return start, (self.cornerPoint - leg.alongBend * wall
                           + leg.towardBend * developed)
        top = self.cornerPoint + leg.towardBend * developed
        return top, top + leg.alongBend * reach

    def weldHole(self, index, radius, kfactor):
        """The weld hole of leg `index` in its flat pattern (as the original Weld's
        keyhole, per leg): the circle of `radius` around the corner point and the
        triangle corner point - tangent point - gap point, the tangent point where the
        line from the gap point touches the circle on the tab's side. The tangent point
        can lie before the corner point, on the bend: the bend is cut up to the tangent
        line there too, so the tab's edge runs on along the bend's cut."""
        corner = self.cornerPoint
        _, gapPoint = self._weldPoints(index, kfactor)
        circle = Part.Face(Part.Wire(Part.makeCircle(radius, corner, self.faceNormal)))
        distance = (gapPoint - corner).Length
        if radius >= distance - _CORNER_TOL:
            raise _cornerError("Radius is too big use Circular type instead")
        along = _unit(gapPoint - corner)
        side = _unit(self.faceNormal.cross(along))
        if side.dot(self.legs[index].alongBend) > 0:
            side = -side        # Into the leg, also where the flange ends at the corner point.
        angle = math.acos(radius / distance)
        tangent = corner + (along * math.cos(angle) + side * math.sin(angle)) * radius
        # Wound like the circle on both legs: faces with opposite normals are not merged, and
        # the bend would be cut with several tools lying against each other.
        points = [corner, tangent, gapPoint]
        if (tangent - corner).cross(gapPoint - corner).dot(self.faceNormal) < 0:
            points.reverse()
        hole = circle.fuse(_polygonFace(points))
        hole = hole.removeSplitter()
        return hole.Faces[0] if len(hole.Faces) == 1 else hole

    def weldReach(self, index):
        """How far the weld tab of leg `index` runs past the corner point, along its bend
        line: up to the gap point, where its flange ends, on the line where the flange
        starts on the selected face's side. Mitered: at its `endPlane`. As it is (Miter
        off): the flange edge past the corner (`closest_edge`, as the original Weld)."""
        leg = self.legs[index]
        if self.inside:
            return self._insideReach(leg)
        if not self.mitered:
            # The upper corner of a box: the bend ends at its rim's corner (`weldRims`).
            end = self.cornerPoint if self.rimStarts is None else self.rimStarts[index]
            flangeEdge = closest_edge(self.shape, leg.edge, end)
            if flangeEdge is None:
                return self._flangeReach(leg) if self.rimStarts is None else 0.0
            return max(flangeEdge.Length - (self.cornerPoint - end).Length, 0.0)
        planePoint, planeNormal = self.endPlane(index, self.gap, self.overlap)
        rate = leg.alongBend.dot(planeNormal)
        if rate < 1e-9:
            return 0.0
        start = self._flangeStart(leg)
        return max((planePoint - start).dot(planeNormal) / rate, 0.0)

    def _flangeReach(self, leg):
        """`weldReach` of a corner as it is whose bend does not end at the corner point (cut
        by an old weld hole or relief, or by a perforation): how far the flange's own surface
        on the selected face's side runs past the corner point, along the line where the
        flange starts. 0 if it ends before it."""
        self._flange(leg)
        start = self._flangeStart(leg)
        normal = leg.flangeNormal if leg.selectedOuter else -leg.flangeNormal
        step = self.thk * 1e-3
        line = Part.makeLine(start - leg.alongBend * leg.far, start + leg.alongBend * self.size)
        line.translate(leg.flangeDir * step)
        reach = 0.0
        for face in self.shape.Faces:
            if (not isinstance(face.Surface, Part.Plane)
                    or face.normalAt(0, 0).dot(normal) < 1 - 1e-6
                    or abs((face.Surface.Position - start).dot(normal)) > _CORNER_TOL * 10):
                continue
            for edge in face.common(line).Edges:
                ends = [(vertex.Point - start).dot(leg.alongBend) for vertex in edge.Vertexes]
                # Only what runs through the corner: past it on its own it is no part of this
                # flange.
                if min(ends) > _CORNER_TOL or max(ends) <= reach:
                    continue
                reach = max(ends)
                # The end on the line itself, not a step above it.
                for vertex in face.Vertexes:
                    offset = vertex.Point - start
                    along = offset.dot(leg.alongBend)
                    if (abs(along - reach) < step * 10
                            and (offset - leg.alongBend * along).Length < _CORNER_TOL * 10):
                        reach = along
                        break
        return max(reach, 0.0)

    def _oldTab(self, leg, whole, developed, kfactor):
        """Outside corners as they are: if an earlier weld added a tab to the bend of `leg`
        past the corner point, a tool that removes it and the bend up to `whole` from the
        corner point; else None. It stays on this leg's side of the miter: past it is the
        other leg."""
        tool = self._bendTool(leg, self._legRect(leg, -self.size / 4.0, 0.0, 0.0, developed),
                              kfactor)
        half = _halfSpace(*self.cutPlane(self.legs.index(leg), 0.0), self.size)
        if self.shape.common(tool.common(half)).Volume < (self.thk * 0.01) ** 3:
            return None
        if whole > 0:
            tool = self._bendTool(leg, self._legRect(leg, -self.size / 4.0, whole, 0.0,
                                                     developed), kfactor)
        return tool.common(half)

    def _insideReach(self, leg, atFlange=False):
        """Inside corner: how far from the corner point (along its bend line, into the
        leg) the bend of `leg` is whole across its width, up to its flange, in the corner
        as it is or as `build` mitered it. Lines along the bend axis through the middle
        of the sheet, spread over the bend's arc, each start where they enter the
        material; the furthest start counts (on walls past 90 degrees a mitered bend is cut
        back furthest around its middle, not at its top). Only this leg's side of the
        plane the bends meet on counts: past it a line runs through the other leg. The
        weld tab fills the bend from there back to the corner point. `atFlange`: only
        where the bend meets its flange, in the middle of the sheet (None: not found).
        Measured once per shape and leg."""
        shape = getattr(self, "built", None) if self.mitered else self.shape
        if shape is None:
            shape = self.shape
        if self._reaches[0] is not shape:
            self._reaches = shape, {}
        found = self._reaches[1]
        key = self.legs.index(leg), atFlange, self.rimStarts is None, self._bulging(leg)
        if key not in found:
            found[key] = self._measureReach(leg, shape, atFlange)
        return found[key]

    def _bulging(self, leg):
        """Inside corners: whether the bend of `leg` can bulge past the miter plane before it
        reaches its wall: bends of more than 90 degrees, the upper corner of a hat, and the bend
        of an overlapping wall, which runs on past that plane."""
        return (self.cover == self.legs.index(leg) or self.rimStarts is not None
                or math.degrees(leg.bendAngle) > 90.0 + 1e-3)

    def _measureReach(self, leg, shape, atFlange):
        """See `_insideReach`."""
        self._flange(leg)
        surface = leg.cyl.Surface
        axis = _unit(surface.Axis)
        center = surface.Center + axis * (self.cornerPoint - surface.Center).dot(axis)
        outNormal = leg.flangeNormal if leg.selectedOuter else -leg.flangeNormal
        # Where the bend ends at its flange, half the thickness in.
        top = self._flangeStart(leg) - outNormal * (self.thk / 2.0)
        top = top + axis * (self.cornerPoint - top).dot(axis)
        radial = top - center
        # The bend's start (on the flat face, half the thickness in): `radial` turned back
        # by the bend angle, the way that lands in the flat sheet.
        flatMiddle = self.cornerPoint - leg.normal * (self.thk / 2.0)
        degrees = math.degrees(leg.bendAngle)
        sign = min((1.0, -1.0), key=lambda sign: abs(
            (center + FreeCAD.Rotation(axis, -sign * degrees).multVec(radial)
             - flatMiddle).dot(leg.normal)))
        index = self.legs.index(leg)
        planePoint, planeNormal = self.cutPlane(index, 0.0)
        rate = -leg.alongBend.dot(planeNormal)      # Change along a line into the leg.
        big = self.size
        reach, middle = None, None
        # Bulging bends are cut back furthest at a surface: lines close to both as well.
        depths = (0.0, -0.48, 0.48) if self._bulging(leg) else (0.0,)
        fractions = (1.0,) if atFlange else (0.1, 0.25, 0.4, 0.55, 0.7, 0.85, 0.97)
        for fraction, depth in [(fraction, depth) for depth in depths
                                for fraction in fractions]:
            probe = center + FreeCAD.Rotation(axis, -sign * degrees * (1.0 - fraction)
                                              ).multVec(radial * (
                                                  1.0 + depth * self.thk / radial.Length))
            begin = -big if self.inside else 0.0
            if rate < -1e-9:
                begin = max(begin, (planePoint - probe).dot(planeNormal) / rate)
            line = Part.makeLine(probe - leg.alongBend * begin, probe - leg.alongBend * big)
            entry = None
            for edge in line.common(shape).Edges:
                for vertex in edge.Vertexes:
                    along = (probe - vertex.Point).dot(leg.alongBend)   # Into the leg.
                    if along > -_CORNER_TOL and (entry is None or along < entry):
                        entry = along
            if entry is not None:
                reach = entry if reach is None else max(reach, entry)
                middle = entry if middle is None else middle
        if atFlange:
            return middle       # An old relief can have cut it at a slant: half way in.
        return max(reach, 0.0) if reach is not None else 0.0

    def _flangeStart(self, leg):
        """The line where the flange of `leg` starts on the selected face's side: a point
        on it next to the corner point (its direction is the bend axis)."""
        axis = _unit(leg.cyl.Surface.Axis)
        tangent = leg.tangent + leg.flangeNormal * self.thk if leg.selectedOuter else leg.tangent
        return tangent + axis * (self.cornerPoint - tangent).dot(axis)

    def _bendTool(self, leg, face, kfactor, margin=None):
        """`face` (flat pattern, on the bend of `leg`) wrapped onto the bend, as a solid a
        little (`margin`, default 1 % of the thickness) thicker than the sheet."""
        if margin is None:
            margin = self.thk * 0.01
        outward = self.faceNormal * margin
        if leg.selectedOuter:
            axis = _unit(leg.towardBend.cross(self.faceNormal))
        else:
            axis = _unit(self.faceNormal.cross(leg.towardBend))
        moved = face.copy()
        # bend_solid puts the bend on the side the face's normal points to: it must be the
        # flat face's outward normal (the leg's flat pattern rectangles are wound either
        # way round).
        if moved.normalAt(0, 0).dot(self.faceNormal) < 0:
            moved.reverse()
        moved.translate(outward)
        edge = Part.makeLine(self.cornerPoint + outward,
                             self.cornerPoint + outward - leg.alongBend)
        return bend_solid(
            moved, edge, leg.innerRadius - margin, self.thk + 2 * margin,
            leg.innerRadius + kfactor * self.thk, axis, leg.selectedOuter, tolerance=1e-7)

    def _flangeTool(self, leg, face, developed):
        """`face` (flat pattern, beyond the bend of `leg`) moved onto the flange, as a solid
        a little thicker than the sheet."""
        outNormal = leg.flangeNormal if leg.selectedOuter else -leg.flangeNormal
        tangent = self._flangeStart(leg)
        flat = _frame(self.cornerPoint + leg.towardBend * developed,
                      -leg.alongBend, leg.towardBend, self.faceNormal)
        flange = _frame(tangent, -leg.alongBend, leg.flangeDir, outNormal)
        moved = face.copy()
        moved.transformShape(flange * flat.inverse())
        margin = self.thk * 0.01
        moved.translate(outNormal * margin)
        return moved.extrude(-outNormal * (self.thk + 2 * margin))

    def cutRelief(self, shape, relief, size, ratio, kfactor, sketch=None, offset=None):
        """Cut the relief type into the corner `shape` (mitered by `build`, or as it is)
        with the tools of `reliefTools`. Loose pieces cut off are dropped."""
        tools = self.reliefTools(relief, size, ratio, kfactor, sketch, offset)
        if not tools:
            return shape
        sheet, others = self._splitSheet(shape)
        result = self._refined(self._cutChecked(sheet, tools))
        _debugShow(result, "ReliefResult")
        return self._mainSolid(result, others)

    def reliefTools(self, relief, size, ratio, kfactor, sketch=None, offset=None,
                    flatOnly=False):
        """The solids `cutRelief` cuts: the relief drawn in the flat pattern
        (`reliefFaces`) cut from the flat face, wrapped onto each bend and moved onto
        each flange. Each leg gets the whole relief, so its wall is cut all the way up to
        the miter (the flange runs on past the corner point); what is cut from a flange
        stays on its side of the miter (`limitPlane`; Miter off: the seam, as with gap 0
        and no overlap), so it never cuts the other wall. The bends are cut from the
        corner point on; their cuts are not trimmed. Inside corners (the corner square
        lies in the notch): the flat face is cut around the notch, and each bend's cut
        stays on its own side of the plane the bends meet on (`miterPlane`). The same
        tools in both modes: only the material they cut differs. A single bend (`single`)
        has no other leg to stay clear of: nothing is trimmed there. `flatOnly`: without the
        bends' tools, as ([flat face's], [[flange 1's], [flange 2's]])."""
        for leg in self.legs:
            if leg.cyl is not None:
                self._flange(leg)
        big = self.size
        gap = getattr(self, "gap", 0.0)
        overlap = getattr(self, "overlap", "None")
        minArea = (self.thk * 1e-3) ** 2
        margin = self.thk * 0.01
        tools = []
        corner = self.cornerPoint
        faces = []
        for index in range(2):
            with self._inPlane(index):
                found = self.reliefFaces(relief, size, ratio, kfactor, sketch, offset)
                if found is None:
                    return []
                faces.append(found[index])
                if index == 1 and not self.tilted:
                    break       # One flat face: cut once.
                wedge = _polygonFace([
                    corner, corner - self.legs[0].alongBend * big,
                    corner - (self.legs[0].alongBend + self.legs[1].alongBend) * big,
                    corner - self.legs[1].alongBend * big])
                if relief in ("Square", "Square-Scaled") and not self.single:
                    flat = self._squareFlat(relief, size, ratio, kfactor, wedge)
                elif self.inside:
                    # The flat face lies all around the notch (the wedge between the bend
                    # lines).
                    flat = found[0].fuse(found[1]).cut(wedge)
                else:
                    flat = found[0].fuse(found[1]).common(wedge)
                if flat is None or flat.Area <= minArea:
                    continue
                flat.translate(self.faceNormal * margin)
                tool = flat.extrude(-self.faceNormal * (self.thk + 2 * margin))
                if self.tilted:
                    # Each rim is cut in its own plane, up to the miter.
                    tool = tool.common(_halfSpace(*self.cutPlane(index, 0.0), big))
                    if not tool.Solids:
                        continue
                tools.append(tool)
        flangeTools = [[], []]
        for index, leg in enumerate(self.legs):
            face = faces[index]
            if leg.cyl is None or face.Area < minArea:
                continue
            with self._inPlane(index):
                developed = self.developedLength(leg, kfactor)
                legTools = []
                # The bend's cut runs from the corner point on (where the mitered bend ends):
                # its cut is its own.
                # A single bend can run on past the side edge: it is cut there too.
                bend = face.common(self._legRect(leg, -big if self.single else 0.0, big,
                                                 0.0, developed))
                for part in [] if flatOnly else bend.Faces:
                    if part.Area > minArea:
                        tool = self._bendTool(leg, part, kfactor)
                        if self.inside and not self.single:
                            # The bends lie on each other in the notch: each is cut on its
                            # own side of the plane they meet on only. At that plane, not
                            # `gap` / 2 back where the mitered bend ends: a tool face lying on
                            # the bend's end face leaves sliver faces.
                            tool = tool.common(_halfSpace(*self.cutPlane(index, 0.0), big))
                        if tool.Solids:
                            tools.append(tool)
                flange = face.common(self._legRect(leg, -big, big, developed, big))
                for part in flange.Faces:
                    if part.Area > minArea:
                        legTools.append(self._flangeTool(leg, part, developed))
            if not legTools:
                continue
            if self.single:
                tools += legTools
                continue
            # The flange runs on past the corner point up to the miter (or as far as it
            # does): cut it there, on this leg's side of the miter (the seam) only.
            planePoint, planeNormal = self.limitPlane(index, gap, overlap)
            ownSide = _halfSpace(planePoint, planeNormal, big)
            for tool in legTools:
                tool = tool.common(ownSide)
                if tool.Solids:
                    (flangeTools[index] if flatOnly else tools).append(tool)
        if flatOnly:
            return tools, flangeTools
        for number, tool in enumerate(tools, 1):
            _debugShow(tool, "Relief%d" % number)
        return tools

    def _cutChecked(self, sheet, tools):
        """sheet.cut(tools), checked: one tool at a time (the tools' surfaces wrapped onto
        a bend make every boolean slow, so each tool is cut once and what it removed is
        read from the volumes). A cut that removes nothing is checked: a tool that holds
        none of the sheet only touches it (e.g. a bend cut lying in the corner opening,
        against the other leg) and is dropped; one that does hold material made the cut
        fail without an error, as does a cut that raises or gives an invalid shape.
        Those tools are cut together the slower, checked way (`_cutTogether`). The common
        can fail the same way and find nothing, too: where a cut removes nothing (or next to
        nothing) points all over the tool are looked up in the sheet (`_missedPoints`), after
        any other cut only its centre. A cut can also leave a stray face standing in the hole
        (`_leftFaces`). A missed cut is made another way (`_cutMissed`)."""
        least = (self.thk * 1e-3) ** 3
        result = sheet
        failed = []
        for tool in tools:
            try:
                cut = result.cut(tool)
            except Part.OCCError:
                cut = None
            if cut is not None and cut.isValid() and result.Volume - cut.Volume > least:
                # A failed cut can also remove a numerical remnant only.
                missed = []
                if (result.Volume - cut.Volume < self.thk ** 3 * 0.01
                        or self._centreInside(cut, tool)):
                    missed = self._missedPoints(cut, tool)
                if missed or self._leftFaces(cut, tool):
                    cut = self._cutMissed(result, tool, missed)
                result = cut
                continue
            try:
                held = result.common(tool).Volume
            except Part.OCCError:
                held = None
            if held is not None and held <= least:
                missed = self._missedPoints(result, tool)
                if missed:
                    result = self._cutMissed(result, tool, missed)
                continue        # Otherwise it only touches the sheet.
            failed.append(tool)
        if failed:
            result = self._cutTogether(result, failed)
        return result

    @staticmethod
    def _centreInside(sheet, tool):
        """Whether the centre of mass of a solid of `tool` lies inside that solid and inside
        `sheet`: they overlap, whatever a boolean says."""
        return any(solid.isInside(solid.CenterOfMass, _CORNER_TOL, False)
                   and any(body.isInside(solid.CenterOfMass, _CORNER_TOL, False)
                           for body in sheet.Solids)
                   for solid in tool.Solids)

    def _missedPoints(self, sheet, tool, count=8):
        """Points of `tool` that lie inside `sheet`: they overlap there, whatever a boolean
        says. Looks at a grid (`count` each way) over the middle of the sheet: half the
        tool's depth below its largest face."""
        tolerance = self.thk * 1e-3
        depth = self.thk * 0.51     # The tools stick out 1 % of the thickness.
        found = []
        for solid in tool.Solids:
            face = max(solid.Faces, key=lambda face: face.Area)
            u1, u2, v1, v2 = face.ParameterRange
            for step in range(count * count):
                u = u1 + (u2 - u1) * (step % count + 0.5) / count
                v = v1 + (v2 - v1) * (step // count + 0.5) / count
                if not face.isPartOfDomain(u, v):
                    continue
                point = face.valueAt(u, v) - face.normalAt(u, v) * depth
                if (any(body.isInside(point, tolerance, False) for body in sheet.Solids)
                        and solid.isInside(point, tolerance, False)):
                    found.append(point)
        return found

    def _leftFaces(self, result, tool, count=3):
        """Faces of `result` (cut with `tool`) that lie inside `tool`: a cut that worked leaves
        none there. OCC can leave a stray piece of the sheet's surface standing in the hole, in
        a valid shape whose volume is almost right. Looks at the faces near the tool only."""
        tolerance = self.thk * 2e-3
        box = tool.BoundBox
        box.enlarge(self.thk * 0.01)
        found = []
        for face in result.Faces:
            if not box.isInside(face.BoundBox):
                continue
            u1, u2, v1, v2 = face.ParameterRange
            for step in range(count * count):
                u = u1 + (u2 - u1) * (step % count + 0.5) / count
                v = v1 + (v2 - v1) * (step // count + 0.5) / count
                if not face.isPartOfDomain(u, v):
                    continue
                point = face.valueAt(u, v)
                # The hole's own walls lie on the tool's surface, where isInside is not
                # reliable.
                if (tool.Solids[0].isInside(point, tolerance, False)
                        and tool.Shells[0].distToShape(Part.Vertex(point))[0] > tolerance):
                    found.append(face)
                    break
        return found

    def _cutMissed(self, sheet, tool, missed):
        """sheet.cut(tool) for a tool the plain cut fails with, without an error
        (seen where its faces lie on those of an earlier cut, and where an old relief cuts
        across the bend): with a fuzzy tolerance, then in two parts, split across the bend
        or along it. `missed`: points of the tool in the sheet, which the cut has to
        remove."""
        least = (self.thk * 1e-3) ** 3
        tolerance = self.thk * 1e-3
        _log.debug("relief cut failed without an error (%d points left): cut another way",
                   len(missed))

        def splits():
            yield [tool]
            for leg in self.legs:
                if leg.cyl is None:
                    continue
                axis = _unit(leg.cyl.Surface.Axis)
                center = leg.cyl.Surface.Center
                arm = self.cornerPoint - center
                arm -= axis * arm.dot(axis)
                if axis.cross(arm).dot(leg.towardBend) < 0:
                    axis = -axis
                for part in (0.5, 0.4):
                    turn = FreeCAD.Rotation(axis, math.degrees(leg.bendAngle * part))
                    yield halves(center, _unit(axis.cross(turn.multVec(arm))))
                yield halves(tool.Solids[0].CenterOfMass, leg.alongBend)

        def halves(point, normal):
            parts = [tool.common(_halfSpace(point, side, self.size))
                     for side in (normal, -normal)]
            return [part for part in parts if part.Solids]

        for parts in splits():
            for fuzzy in (0.0, self.thk * 1e-5, self.thk * 1e-4):
                if len(parts) == 1 and not fuzzy:
                    continue        # The cut that failed.
                result = sheet
                try:
                    for part in parts:
                        result = result.cut(part, fuzzy) if fuzzy else result.cut(part)
                except Part.OCCError:
                    continue
                if (result.isValid() and sheet.Volume - result.Volume > least
                        and not any(body.isInside(point, tolerance, False)
                                    for body in result.Solids for point in missed)
                        and not any(self._leftFaces(result, part) for part in parts)):
                    return result
        raise _cornerError("Could not cut the relief")

    def _cutTogether(self, sheet, tools):
        """sheet.cut(tools) for the tools `_cutChecked` could not cut one at a time. A
        tool that only touches the sheet (e.g. a bend cut lying in the corner opening,
        against the other leg) can make the cut fail without an error, leaving the sheet
        as it was: such tools are dropped, and the cut is also tried with the tools
        fused first. Keeps the valid result that removes most. If neither gives a valid
        result (seen on an old relief in a part rotated in space), the cut is retried
        with a fuzzy tolerance, and one tool at a time."""
        least = (self.thk * 1e-3) ** 3
        useful = []
        expected = 0.0      # What the tools hold of the sheet (None: unknown).
        for tool in tools:
            try:
                held = sheet.common(tool).Volume
            except Part.OCCError:
                useful.append(tool)
                expected = None
                continue
            if held > least:
                useful.append(tool)
                if expected is not None:
                    expected += held
        if not useful:
            return sheet
        best = None
        triedSeparate = expected is not None
        if triedSeparate:
            # The usual case: the tools do not overlap each other and the plain cut
            # removes exactly what they hold of the sheet. Then there is nothing to
            # compare it with.
            try:
                result = sheet.cut(useful)
            except Part.OCCError:
                result = None
            if result is not None and result.isValid():
                removed = sheet.Volume - result.Volume
                if abs(removed - expected) <= max(least, expected * 1e-4):
                    return result
                best = result
        for attempt in ("separate", "fused"):
            if attempt == "separate" and triedSeparate:
                continue
            try:
                if attempt == "separate":
                    result = sheet.cut(useful)
                elif len(useful) > 1:
                    result = sheet.cut(useful[0].fuse(useful[1:]))
                else:
                    continue
            except Part.OCCError:
                continue
            if result.isValid() and (best is None or result.Volume < best.Volume):
                best = result
        if best is None:
            best = self._cutFallback(sheet, useful)
        if best is None:
            raise _cornerError("Could not cut the relief")
        return best

    def _cutFallback(self, sheet, tools):
        """sheet.cut(tools) when the plain cut fails: with a fuzzy tolerance, then one
        tool at a time (each step fuzzy if needed). A tool that only grazes the sheet (a
        negligible overlap, e.g. a bend cut touching the surface of an old relief) and
        cannot be cut validly is skipped. None if nothing gives a valid result."""
        fuzzies = (self.thk * 1e-5, self.thk * 1e-4)
        negligible = self.thk ** 3 * 1e-3

        def cut(base, tool):
            for fuzzy in (0.0,) + fuzzies:
                try:
                    result = base.cut(tool, fuzzy) if fuzzy else base.cut(tool)
                except Part.OCCError:
                    continue
                if result.isValid():
                    return result
            try:
                if base.common(tool).Volume < negligible:
                    return base
            except Part.OCCError:
                pass
            return None

        for fuzzy in fuzzies:
            try:
                result = sheet.cut(tools, fuzzy)
            except Part.OCCError:
                continue
            if result.isValid():
                return result
        result = sheet
        for tool in tools:
            result = cut(result, tool)
            if result is None:
                return None
        return result

    def _splitSheet(self, shape):
        """(sheet, other bodies) of `shape`: the other bodies are the ones the corner was
        not on (unchanged), the sheet is all the rest (with loose pieces a relief may have
        cut off)."""
        def same(solid, other):
            return (abs(solid.Volume - other.Volume) <= 1e-6 * max(other.Volume, 1.0)
                    and (solid.BoundBox.Center - other.BoundBox.Center).Length < _CORNER_TOL)
        others, sheet = [], []
        for solid in shape.Solids:
            (others if any(same(solid, other) for other in self.others) else sheet).append(
                solid)
        return Part.makeCompound(sheet), others

    def _mainSolid(self, result, others=None):
        """Keep the sheet: drop loose pieces, put the other bodies back."""
        if len(result.Solids) > 1:
            result = max(result.Solids, key=lambda solid: solid.Volume)
        elif result.Solids:
            result = result.Solids[0]
        others = self.others if others is None else others
        if others:
            result = Part.makeCompound([result] + others)
        return result

    def bendEdges(self, shape):
        """The straight bend edges of a mitered `shape` that end at the corner (for
        cutting a relief into the mitered corner). They end where the first of the
        bend's cut planes crosses the bend line."""
        found = []
        for index, leg in enumerate(self.legs):
            match = None
            # Where the bend line meets its nearest cut plane, from the corner point.
            back = None
            for planePoint, planeNormal in self.legPlanes(
                    index, getattr(self, "gap", 0.0), getattr(self, "overlap", "None"))[0]:
                rate = leg.alongBend.dot(planeNormal)
                if rate < 1e-6:
                    continue
                crossing = -(self.cornerPoint - planePoint).dot(planeNormal) / rate
                back = crossing if back is None else min(back, crossing)
            if back is None:
                raise _cornerError("Could not find the bend edges of the mitered corner")
            end = self.cornerPoint + leg.alongBend * back
            for edge in shape.Edges:
                points = [vertex.Point for vertex in edge.Vertexes]
                tolerance = _CORNER_TOL * 10
                offsets = [point - self.cornerPoint for point in points]
                if len(points) != 2 or min((point - end).Length for point in points) > tolerance:
                    continue    # Not ending at the corner.
                if any(offset.cross(leg.alongBend).Length > tolerance for offset in offsets):
                    continue    # Not on this leg's bend line.
                if any(offset.dot(leg.alongBend) > back + tolerance for offset in offsets):
                    continue    # Past the end.
                faces = shape.ancestorsOfType(edge, Part.Face)
                flat = any(isinstance(face.Surface, Part.Plane)
                           and abs(face.Surface.Axis.dot(self.faceNormal)) > 1 - 1e-6
                           for face in faces)
                bend = any(isinstance(face.Surface, Part.Cylinder) for face in faces)
                if flat and bend:
                    match = edge
                    break
            if match is None:
                raise _cornerError("Could not find the bend edges of the mitered corner")
            found.append(match)
        return found


def smCornerR(reliefsketch="Circle", size=3.0, ratio=1.0, xoffset=0.0, yoffset=0.0, kfactor=0.5,
              sketch=None, flipped=False, selEdgeNames="", MainObject=None, miter=False,
              miterGap=0.0, miterOverlap="None", refine=True):
    """Apply a corner relief: to the corner as it is, or with `miter` to the mitered
    corner.

    With `miter` the corner is closed first (`SMCorner.build`: flanges cut square,
    `miterGap` apart, `miterOverlap` "None" (open), "Left" or "Right"). The relief type
    is drawn into the flat bends before they are bent (`SMCorner.buildRelieved`; without the
    miter it is cut into the corner as it is, `SMCorner.cutRelief`), and so are Weld's tabs
    (`SMCorner.buildWelded`; without the miter `SMCorner.weld`). Relief type "None": no
    relief. The ratio of Circle-Scaled and
    Square-Scaled is at least 1; a Circle or Square smaller than that raises an error
    (`SMCorner.checkSize`).

    One of the two edges can be a side edge without a bend (the end of a single bend, as on
    an L profile): reliefs only, no miter and no weld.

    Hat and box profiles have a second corner, between the upper bends and the rims
    (`SMCorner.otherCorner`). The edges of either can be selected. The miter closes both and
    the relief goes to both, so the result does not depend on which was selected (a sketch
    only to the selected one: it is drawn at one place). Without the miter the relief is
    applied to the selected corner only.

    `refine`: merge the split faces of the result.
    """
    resultSolid = MainObject.Shape.copy()
    REdgelist = []
    for selEdgeName in selEdgeNames:
        REdge = resultSolid.getElement(SheetMetalTools.getElementFromTNP(selEdgeName))
        REdgelist.append(REdge)
    if len(REdgelist) != 2:
        raise _cornerError("Select exactly two bend edges")

    if not miter and reliefsketch == "None":
        return resultSolid
    if reliefsketch in ("Circle-Scaled", "Square-Scaled"):
        # Below 1 a scaled relief lies within the opening the miter leaves and cuts
        # nothing (the task panel has the same minimum). Weld-Scaled: the ratio is the
        # hole's diameter, any value from 0.
        ratio = max(ratio, 1.0)
    corner = SMCorner(resultSolid, REdgelist[0], REdgelist[1], allowTilted=True, refine=refine)
    if corner.single and (miter or "Weld" in reliefsketch):
        raise _cornerError("%s needs two bends: one of the selected edges has no bend"
                           % ("The miter" if miter else "Weld"))
    other = corner.otherCorner(resultSolid)
    upperSelected = other is not None and other.isBase(corner) and not corner.isBase(other)
    if upperSelected and miter:
        corner = other      # The miter is built from the base corner.
    offset = FreeCAD.Vector(xoffset, yoffset, 0)
    diameter = max(ratio if reliefsketch == "Weld-Scaled" else size, 0.0)
    if miter:
        # Bends beyond the rims are a corner of their own and stay as they are.
        others = corner.others
        corner, rest = corner.separate()
        result = _miteredCorner(corner, upperSelected, miterGap, miterOverlap, reliefsketch, size,
                                ratio, diameter, kfactor, sketch, offset)
        return result if rest is None else corner.rejoin(result, rest, others)
    if "Weld" not in reliefsketch:
        corner.checkSize(reliefsketch, size, kfactor)
        return corner.cutRelief(resultSolid, reliefsketch, size, ratio, kfactor, sketch, offset)
    if upperSelected:
        welded = corner.weldRims(resultSolid, kfactor, diameter)
        if welded is not None:
            return welded
        corner.rimStarts, corner.wallEnds, corner.cover = None, [None, None], None
    return corner.weld(resultSolid, kfactor, diameter / 2.0)


def _miteredCorner(corner, upperSelected, miterGap, miterOverlap, reliefsketch, size, ratio,
                   diameter, kfactor, sketch, offset):
    """`smCornerR` with the miter: `corner` is the base corner, `upperSelected` whether the
    upper one was selected."""
    if reliefsketch == "None":
        return corner.build(miterGap, miterOverlap)
    if "Weld" not in reliefsketch:
        corner.gap = max(miterGap, 0.0)
        corner.overlap = miterOverlap
        # A sketch goes to the selected corner only.
        both = reliefsketch != "Sketch"
        upper = corner.upperCorner(corner.shape) if both or upperSelected else None
        for target in (corner, upper):
            if target is not None:
                target.checkSize(reliefsketch, size, kfactor)
        shape = corner.buildRelieved(miterGap, miterOverlap, reliefsketch, size, ratio, kfactor,
                                     sketch, offset, base=both or not upperSelected, upper=upper)
        if both and upper is None:
            # Damaged so that it is only found on the mitered part.
            upper = corner.upperCorner(shape)
            if upper is not None:
                upper.checkSize(reliefsketch, size, kfactor)
                shape = upper.cutRelief(shape, reliefsketch, size, ratio, kfactor)
        return shape
    return corner.buildWelded(miterGap, miterOverlap, kfactor, diameter)


_reliefTypes = [
    "Circle",
    "Circle-Scaled",
    "Square",
    "Square-Scaled",
    "Weld",
    "Weld-Scaled",
    "Sketch",
    "None",
]


class SMCornerRelief:
    """Add Corner Relief to SheetMetal Bends."""

    def __init__(self, obj, selobj, sel_items):
        _tip_ = FreeCAD.Qt.translate("App::Property", "Corner Relief Type")
        obj.addProperty("App::PropertyEnumeration", "ReliefSketch", "Parameters", _tip_
        ).ReliefSketch = _reliefTypes
        _tip_ = FreeCAD.Qt.translate("App::Property", "Base object")
        obj.addProperty("App::PropertyLinkSub", "baseObject", "Parameters", _tip_
        ).baseObject = (selobj, sel_items)
        _tip_ = FreeCAD.Qt.translate("App::Property", "Size of Shape")
        obj.addProperty("App::PropertyLength", "Size", "Parameters", _tip_).Size = 3.0
        _tip_ = FreeCAD.Qt.translate("App::Property", "Size Ratio of Shape")
        obj.addProperty("App::PropertyFloat", "SizeRatio", "Parameters", _tip_).SizeRatio = 1.0
        _tip_ = FreeCAD.Qt.translate("App::Property", "Neutral Axis Position")
        obj.addProperty("App::PropertyFloatConstraint", "kfactor", "Parameters", _tip_
        ).kfactor = (0.4, 0.0, 1.0, 0.01)
        _tip_ = FreeCAD.Qt.translate("App::Property", "Corner Relief Sketch")
        obj.addProperty("App::PropertyLink", "Sketch", "Parameters1", _tip_)
        _tip_ = FreeCAD.Qt.translate("App::Property", "Gap from side one")
        obj.addProperty("App::PropertyDistance", "XOffset", "Parameters1", _tip_).XOffset = 0.0
        _tip_ = FreeCAD.Qt.translate("App::Property", "Gap from side two")
        obj.addProperty("App::PropertyDistance", "YOffset", "Parameters1", _tip_).YOffset = 0.0
        self.addVerifyProperties(obj)
        # New features only: features from older files get 0 (`addVerifyProperties`).
        obj.MiterGap = 0.1
        SheetMetalTools.taskRestoreDefaults(obj, smCornerReliefDefaultVars)
        obj.Proxy = self

    def addVerifyProperties(self, obj):
        SheetMetalTools.smAddBoolProperty(obj,
                "Miter",
                FreeCAD.Qt.translate("App::Property",
                    "Close the corner: both bends and walls continue up to where they "
                    "meet, the walls cut square to the sheet (see Miter Overlap, Miter "
                    "Gap). The existing corner (old reliefs, weld tabs) is replaced"),
                False)
        SheetMetalTools.smAddLengthProperty(obj,
                "MiterGap",
                FreeCAD.Qt.translate("App::Property",
                    "Miter only: gap between the two walls (open corner: across the gap; "
                    "with overlap: between the edge of one wall and the inside of the "
                    "other). 0 closes the corner"),
                0.0)
        SheetMetalTools.smAddEnumProperty(obj,
                "MiterOverlap",
                FreeCAD.Qt.translate("App::Property",
                    "Miter only: which wall runs past the other and covers its edge, seen "
                    "from outside the corner with the flat face down. None: open corner, "
                    "both walls cut square where they meet"),
                ["None", "Left", "Right"],
                "None")
        SheetMetalTools.smAddBoolProperty(obj,
                "Refine",
                FreeCAD.Qt.translate("App::Property",
                    "Merge the faces the corner relief leaves split. Turn it off if it is "
                    "slow or causes problems"),
                True)
        for name in _obsoleteProperties:
            if hasattr(obj, name):
                obj.removeProperty(name)
        updateMissingParameter(obj)

    def execute(self, fp):
        """Print a short message when doing a recomputation.

        Note:
            This method is mandatory.

        """
        self.addVerifyProperties(fp)
        fp.Shape = smCornerR(reliefsketch=fp.ReliefSketch,
                             ratio=fp.SizeRatio,
                             size=fp.Size.Value,
                             kfactor=fp.kfactor,
                             xoffset=fp.XOffset.Value,
                             yoffset=fp.YOffset.Value,
                             sketch=fp.Sketch,
                             selEdgeNames=fp.baseObject[1],
                             MainObject=fp.baseObject[0],
                             miter=fp.Miter,
                             miterGap=fp.MiterGap.Value,
                             miterOverlap=fp.MiterOverlap,
                             refine=fp.Refine)
        SheetMetalTools.smHideObjects(fp.baseObject[0], fp.Sketch)


def hasTwoBends(shape, edgeNames):
    """Both edges lie on a bend (miter and weld need that)."""
    edges = [shape.getElement(SheetMetalTools.getElementFromTNP(name)) for name in edgeNames]
    return all(any(isinstance(face.Surface, Part.Cylinder)
                   for face in shape.ancestorsOfType(edge, Part.Face)) for edge in edges[:2])


def lastReliefType(miter):
    """Relief type for a new feature made in the GUI: the one last confirmed in the task
    panel (`saveReliefType`), at first Circle-Scaled. None needs the miter."""
    relief = SheetMetalTools.params.GetString("defaultCornerReliefType", "Circle-Scaled")
    if relief not in _reliefTypes or relief == "Sketch" or (relief == "None" and not miter):
        return "Circle-Scaled"
    return relief


def saveReliefType(relief):
    """Remember the relief type for the next new feature. Not Sketch: a new feature has no
    sketch yet and would fail."""
    if relief != "Sketch":
        SheetMetalTools.params.SetString("defaultCornerReliefType", relief)


def updateMissingParameter(obj):
    """Bring the relief type list of features from older files up to date."""
    items = list(obj.getEnumerationsOfProperty("ReliefSketch"))
    if items == _reliefTypes:
        return
    current = obj.ReliefSketch
    obj.ReliefSketch = _reliefTypes
    if current in _reliefTypes:
        obj.ReliefSketch = current
    elif current == "Miter" and hasattr(obj, "Miter"):
        # "Miter" was briefly a relief type; it is now a toggle applied before the relief.
        obj.Miter = True

###################################################################################################
# Gui code
###################################################################################################


if SheetMetalTools.isGuiLoaded():
    Gui = FreeCAD.Gui
    icons_path = SheetMetalTools.icons_path


    class SMCornerReliefVP(SheetMetalTools.SMViewProvider):
        """Part WB style ViewProvider."""

        def getIcon(self):
            return os.path.join(icons_path, "SheetMetal_AddCornerRelief.svg")

        def getTaskPanel(self, obj):
            return SMCornerReliefTaskPanel(obj)


    class SMCornerReliefPDVP(SMCornerReliefVP):
        """Part Design WB style ViewProvider.

        Note:
            Backward compatibility only.

        """


    class SMCornerReliefTaskPanel:
        """A TaskPanel for the SheetMetal corner relief function."""

        def __init__(self, obj):
            self.obj = obj
            self.form = SheetMetalTools.taskLoadUI("CornerReliefPanel.ui")
            # Make sure all properties are added.
            obj.Proxy.addVerifyProperties(obj)
            self.updateForm()
            self.selEdgesParams = SheetMetalTools.taskConnectSelection(
                self.form.AddRemove, self.form.tree, self.obj, ["Edge"], self.form.pushClearSel)
            self.selSketchParams = SheetMetalTools.taskConnectSelectionSingle(
                self.form.pushSketch, self.form.txtSketch, obj, "Sketch", ("Sketcher::SketchObject", []))
            SheetMetalTools.taskConnectSpin(obj, self.form.unitReliefSize, "Size")
            SheetMetalTools.taskConnectSpin(obj, self.form.floatScaleFactor, "SizeRatio")
            # A value typed below the minimum becomes the minimum (Qt's default reverts
            # it to the previous value).
            from PySide import QtWidgets
            self.form.floatScaleFactor.setCorrectionMode(
                QtWidgets.QAbstractSpinBox.CorrectToNearestValue)
            SheetMetalTools.taskConnectSpin(obj, self.form.floatKFactor, "kfactor")
            SheetMetalTools.taskConnectSpin(obj, self.form.unitXOffset, "XOffset")
            SheetMetalTools.taskConnectSpin(obj, self.form.unitYOffset, "YOffset")
            SheetMetalTools.taskConnectSpin(obj, self.form.unitMiterGap, "MiterGap")
            SheetMetalTools.taskConnectEnum(obj, self.form.comboMiterOverlap, "MiterOverlap")
            SheetMetalTools.taskConnectCheck(obj, self.form.checkMiter, "Miter",
                                             lambda _: self.updateWidgetVisibility())
            SheetMetalTools.taskConnectCheck(obj, self.form.checkRefine, "Refine")
            self.form.groupReliefType.buttonToggled.connect(self.reliefTypeChanged)
            self.form.groupReliefSize.buttonToggled.connect(self.reliefSizingTypeChanged)

        def updateForm(self):
            reliefType = self.obj.ReliefSketch
            if reliefType in ["Circle", "Circle-Scaled"]:
                self.form.radioCircular.setChecked(True)
            elif reliefType in ["Square", "Square-Scaled"]:
                self.form.radioSquare.setChecked(True)
            elif reliefType in ["Weld", "Weld-Scaled"]:
                self.form.radioWeld.setChecked(True)
            elif reliefType == "None":
                self.form.radioNone.setChecked(True)
            else:
                self.form.radioSketch.setChecked(True)

            # Relative is the default, also for the types without a size (Sketch, None).
            if reliefType in ["Square", "Circle", "Weld"]:
                self.form.radioAbsolute.setChecked(True)
            else:
                self.form.radioRelative.setChecked(True)
            self.updateWidgetVisibility()

        def reliefTypeChanged(self, button, checked):
            updateMissingParameter(self.obj)
            if not checked:
                return
            relative = self.form.radioRelative.isChecked()
            if button == self.form.radioCircular:
                self.obj.ReliefSketch = "Circle-Scaled" if relative else "Circle"
            elif button == self.form.radioSquare:
                self.obj.ReliefSketch = "Square-Scaled" if relative else "Square"
            elif button == self.form.radioWeld:
                self.obj.ReliefSketch = "Weld-Scaled" if relative else "Weld"
            elif button == self.form.radioNone:
                self.obj.ReliefSketch = "None"
            else:
                self.obj.ReliefSketch = "Sketch"
            self.updateWidgetVisibility()
            self.obj.Document.recompute()

        def reliefSizingTypeChanged(self, button, checked):
            if not checked:
                return
            curTypeButton = self.form.groupReliefType.checkedButton()
            self.reliefTypeChanged(curTypeButton, True)

        def updateWidgetVisibility(self):
            self.form.frameScaleFactor.setVisible(self.form.radioRelative.isChecked())
            # Below 1 a scaled relief lies within the opening the miter leaves and cuts
            # nothing. Weld-Scaled: the ratio is the hole's diameter, 0 for no hole.
            self.form.floatScaleFactor.setProperty(
                "minimum", 0.0 if self.form.radioWeld.isChecked() else 1.0)
            self.form.frameReliefSize.setVisible(self.form.radioAbsolute.isChecked())
            self.form.groupSketch.setVisible(self.form.radioSketch.isChecked())
            miter = self.form.checkMiter.isChecked()
            # Relief type None only closes the corner: it needs the miter.
            self.form.radioNone.setVisible(miter)
            if not miter and self.form.radioNone.isChecked():
                # Calls reliefTypeChanged, which updates the visibility again.
                self.form.radioCircular.setChecked(True)
                return
            self.form.groupBox_2.setVisible(not self.form.radioNone.isChecked())
            self.form.frameMiterGap.setVisible(miter)

        def isAllowedAlterSelection(self):
            return True

        def isAllowedAlterView(self):
            return True

        def accept(self):
            SheetMetalTools.taskAccept(self)
            SheetMetalTools.taskSaveDefaults(self.obj, smCornerReliefDefaultVars)
            saveReliefType(self.obj.ReliefSketch)
            return True

        def reject(self):
            SheetMetalTools.taskReject(self)


    class AddCornerReliefCommandClass:
        """Add Corner Relief command."""

        def GetResources(self):
            return {
                    # The name of a svg file available in the resources.
                    "Pixmap": os.path.join(icons_path, "SheetMetal_AddCornerRelief.svg"),
                    "MenuText": FreeCAD.Qt.translate("SheetMetal", "Add Corner Relief"),
                    "Accel": "C, R",
                    "ToolTip": FreeCAD.Qt.translate(
                        "SheetMetal",
                        "Corner Relief to metal sheet corner, optionally mitered first.\n"
                        "1. Select 2 Edges (on flat face that shared with bend faces) to "
                        "create Relief on sheetmetal. At the end of a single bend: the "
                        "bend edge and the side edge (no miter or weld).\n"
                        "2. Optionally miter the corner first: the existing corner (e.g. "
                        "from imported files) is replaced.\n"
                        "3. Use Property editor to modify default parameters",
                        ),
                    }

        def Activated(self):
            sel = Gui.Selection.getSelectionEx()[0]
            selobj = Gui.Selection.getSelectionEx()[0].Object
            newObj, activeBody = SheetMetalTools.smCreateNewObject(selobj, "CornerRelief")
            if newObj is None:
                return
            SMCornerRelief(newObj, selobj, sel.SubElementNames)
            twoBends = hasTwoBends(selobj.Shape, sel.SubElementNames)
            newObj.Miter = newObj.Miter and twoBends
            relief = lastReliefType(newObj.Miter)
            newObj.ReliefSketch = ("Circle-Scaled" if "Weld" in relief and not twoBends
                                   else relief)
            SMCornerReliefVP(newObj.ViewObject)
            SheetMetalTools.smAddNewObject(selobj, newObj, activeBody, SMCornerReliefTaskPanel)
            return

        def IsActive(self):
            if (len(Gui.Selection.getSelection()) < 1
                    or len(Gui.Selection.getSelectionEx()[0].SubElementNames) < 2):
                return False
            #    selobj = Gui.Selection.getSelection()[0]
            for selVertex in Gui.Selection.getSelectionEx()[0].SubObjects:
                if not isinstance(selVertex, Part.Edge):
                    return False
            return True


    Gui.addCommand("SheetMetal_AddCornerRelief", AddCornerReliefCommandClass())
