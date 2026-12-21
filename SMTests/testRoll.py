# -*- coding: utf-8 -*-
# #######################################################################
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
# #######################################################################

import math
import unittest

import FreeCAD
import Part
from FreeCAD import Vector

import SheetMetalRoll


def constantK(k):
    return lambda _radius, _thickness: k


def rollFaces(shape):
    """Names of the inside and outside faces of a rolled shape."""
    names = []
    for i, face in enumerate(shape.Faces):
        name = f"Face{i + 1}"
        try:
            SheetMetalRoll.rollThickness(shape, face)
        except SheetMetalRoll.RollException:
            continue
        names.append(name)
    return names


def makeSketch(doc, lines, axis=None, placement=None):
    import Sketcher

    sketch = doc.addObject("Sketcher::SketchObject", "Profile")
    if placement is not None:
        sketch.Placement = placement
    for a, b in lines:
        sketch.addGeometry(Part.LineSegment(Vector(*a, 0), Vector(*b, 0)), False)
    if axis is not None:
        sketch.addGeometry(Part.LineSegment(Vector(*axis[0], 0), Vector(*axis[1], 0)), True)
    doc.recompute()
    return sketch


class TestRoll(unittest.TestCase):
    def check_blank(self, **args):
        k = args["kfactor"]
        shape = SheetMetalRoll.smCreateRoll(**args)
        self.assertTrue(shape.isValid())
        faces = rollFaces(shape)
        self.assertEqual(len(faces), 2, "inside and outside faces")
        expected = SheetMetalRoll.rollBlankSize(**args)
        if len(expected) == 2:
            area = expected[0] * expected[1]
        else:
            r_out, r_in, angle = expected
            area = 0.5 * math.radians(angle) * (r_out ** 2 - r_in ** 2)
        for name in faces:
            solid, flat, thickness = SheetMetalRoll.unrollShape(shape, name, constantK(k))
            self.assertAlmostEqual(thickness, args["thickness"], places=6)
            self.assertAlmostEqual(flat.Area, area, places=3)
            self.assertTrue(solid.isValid())
            self.assertAlmostEqual(solid.Volume, area * thickness, places=2)
            if len(expected) == 2:
                bb = flat.BoundBox
                self.assertAlmostEqual(bb.XLength, expected[0], places=4)
                self.assertAlmostEqual(bb.YLength, expected[1], places=4)
            # The flat blank touches the roll on the neutral surface.
            self.assertLess(solid.distToShape(shape)[0], 1e-6)
        return shape

    def test_cylinder_blank_length(self):
        # Inside diameter 100, t = 2, K = 0.4: neutral diameter 101.6.
        self.check_blank(type_="Cylinder", thickness=2.0, diameter=100.0, height=80.0,
                         gap=0.0, kfactor=0.4)
        length, width = SheetMetalRoll.rollBlankSize(
            type_="Cylinder", thickness=2.0, diameter=100.0, height=80.0, gap=0.0,
            kfactor=0.4)
        self.assertAlmostEqual(length, math.pi * 101.6, places=6)
        self.assertAlmostEqual(width, 80.0, places=6)

    def test_cylinder_seam_gap_and_reference(self):
        self.check_blank(type_="Cylinder", thickness=3.0, diameter=200.0, height=50.0,
                         gap=2.0, kfactor=0.33, reference="Outside")
        length, _width = SheetMetalRoll.rollBlankSize(
            type_="Cylinder", thickness=3.0, diameter=200.0, height=50.0, gap=2.0,
            kfactor=0.33, reference="Outside")
        self.assertAlmostEqual(length, math.pi * (194.0 + 2 * 0.33 * 3.0) - 2.0, places=6)

    def test_partial_cylinder(self):
        self.check_blank(type_="Cylinder", thickness=1.5, diameter=60.0, height=40.0,
                         angle=90.0, gap=0.0, kfactor=0.45, reference="Mean")

    def test_cone_blank(self):
        for reference in SheetMetalRoll.diameter_references:
            self.check_blank(type_="Cone", thickness=2.0, diameter=100.0, topDiameter=60.0,
                             height=80.0, gap=1.0, kfactor=0.4, reference=reference)
        # Inverted cone, closed seam.
        self.check_blank(type_="Cone", thickness=2.0, diameter=60.0, topDiameter=120.0,
                         height=50.0, gap=0.0, kfactor=0.5)

    def test_cone_blank_radii(self):
        # Mean diameters 100 -> 60 over 80: slant 2 * sqrt(20^2 + 40^2).
        r_out, r_in, angle = SheetMetalRoll.rollBlankSize(
            type_="Cone", thickness=2.0, diameter=100.0, topDiameter=60.0, height=80.0,
            gap=0.0, kfactor=0.5, reference="Mean")
        sin_a = 20.0 / math.hypot(20.0, 80.0)
        self.assertAlmostEqual(r_out, 50.0 / sin_a, places=6)
        self.assertAlmostEqual(r_in, 30.0 / sin_a, places=6)
        self.assertAlmostEqual(angle, 360.0 * sin_a, places=6)

    def test_holes_are_unrolled(self):
        args = dict(type_="Cylinder", thickness=2.0, diameter=100.0, height=80.0,
                    gap=1.0, kfactor=0.5)
        shape = SheetMetalRoll.smCreateRoll(**args)
        _solid, plain, _t = SheetMetalRoll.unrollShape(shape, "Face1", constantK(0.5))
        hole = Part.makeCylinder(5.0, 200.0, Vector(0, 0, 40), Vector(-1, 0, 0))
        cut = shape.cut(hole)
        for name in rollFaces(cut):
            _solid, flat, _t = SheetMetalRoll.unrollShape(cut, name, constantK(0.5))
            self.assertEqual(len(flat.Wires), 2)
            # A hole of diameter 10 drilled through the roll stays close
            # to a circle of area 25 pi.  It is unrolled from the selected
            # face, so the inside face gives a slightly larger hole.
            self.assertAlmostEqual(plain.Area - flat.Area, 25.0 * math.pi, delta=2.5)

    def test_rejects_end_faces(self):
        shape = SheetMetalRoll.smCreateRoll(type_="Cone", thickness=2.0, diameter=100.0,
                                            topDiameter=60.0, height=80.0, gap=1.0)
        self.assertEqual(len(rollFaces(shape)), 2)

    def test_feature_and_unfold(self):
        import SheetMetalUnfoldCmd

        doc = FreeCAD.newDocument("RollTest")
        try:
            roll = doc.addObject("Part::FeaturePython", "Roll")
            SheetMetalRoll.SMRoll(roll)
            roll.RollType = "Cone"
            roll.Diameter = 120.0
            roll.TopDiameter = 80.0
            roll.Height = 60.0
            roll.Thickness = 1.5
            roll.KFactor = 0.42
            roll.Placement.Base = Vector(10, 20, 30)
            doc.recompute()
            self.assertTrue(roll.Shape.isValid())
            face = rollFaces(roll.Shape)[0]
            unfold = doc.addObject("Part::FeaturePython", "Unfold")
            SheetMetalUnfoldCmd.SMUnfold(unfold, roll, [face])
            unfold.GenerateSketch = False
            unfold.MaterialSheet = "_manual"
            unfold.KFactorStandard = "ansi"
            unfold.KFactor = 0.42
            doc.recompute()
            self.assertTrue(unfold.Shape.isValid())
            r_out, r_in, angle = SheetMetalRoll.rollBlankSize(
                type_="Cone", thickness=1.5, diameter=120.0, topDiameter=80.0,
                height=60.0, gap=roll.Gap.Value, kfactor=0.42)
            area = 0.5 * math.radians(angle) * (r_out ** 2 - r_in ** 2)
            self.assertAlmostEqual(unfold.Shape.Volume, area * 1.5, places=2)
            # Any face of the rolled sheet (seam or end faces) gives the
            # same blank.
            for i, f in enumerate(roll.Shape.Faces):
                if isinstance(f.Surface, Part.Plane):
                    unfold.baseObject = (roll, [f"Face{i + 1}"])
                    doc.recompute()
                    self.assertNotIn("Invalid", unfold.State)
                    self.assertAlmostEqual(unfold.Shape.Volume, area * 1.5, places=2)
        finally:
            FreeCAD.closeDocument(doc.Name)


class TestRollFromSketch(unittest.TestCase):
    def setUp(self):
        self.doc = FreeCAD.newDocument("RollSketchTest")

    def tearDown(self):
        FreeCAD.closeDocument(self.doc.Name)

    def test_line_on_vertical_axis_is_a_cylinder(self):
        sketch = makeSketch(self.doc, [((50, 0), (50, 80))])
        shape = SheetMetalRoll.smCreateRollFromSketch(sketch, thickness=2.0, gap=1.0,
                                                      kfactor=0.4)
        reference = SheetMetalRoll.smCreateRoll(type_="Cylinder", thickness=2.0,
                                                diameter=100.0, height=80.0, gap=1.0,
                                                kfactor=0.4)
        self.assertTrue(shape.isValid())
        self.assertAlmostEqual(shape.Volume, reference.Volume, places=4)
        # The sketch Y axis is the roll axis.
        self.assertAlmostEqual(shape.BoundBox.YLength, 80.0, places=4)
        length, width = SheetMetalRoll.rollBlankSize(type_="Cylinder", thickness=2.0,
                                                     diameter=100.0, height=80.0,
                                                     gap=1.0, kfactor=0.4)
        faces = rollFaces(shape)
        self.assertEqual(len(faces), 2)
        for name in faces:
            _solid, flat, _t = SheetMetalRoll.unrollShape(shape, name, constantK(0.4))
            self.assertAlmostEqual(flat.BoundBox.XLength, length, places=4)
            self.assertAlmostEqual(flat.BoundBox.YLength, width, places=4)

    def test_construction_axis_and_placement(self):
        placement = FreeCAD.Placement(Vector(5, -3, 12), FreeCAD.Rotation(30, 20, 70))
        # Cone around a slanted construction axis through (10, 10).
        axis = ((10, 10), (10 + 3, 10 + 4))
        ux, uy = 0.6, 0.8   # axis direction
        nx, ny = 0.8, -0.6  # perpendicular, to the right of the axis
        p0 = (10 + 50 * nx, 10 + 50 * ny)
        p1 = (10 + 30 * nx + 80 * ux, 10 + 30 * ny + 80 * uy)
        sketch = makeSketch(self.doc, [(p0, p1)], axis=axis, placement=placement)
        shape = SheetMetalRoll.smCreateRollFromSketch(sketch, thickness=2.0, gap=0.0,
                                                      reference="Mean")
        reference = SheetMetalRoll.smCreateRoll(type_="Cone", thickness=2.0,
                                                diameter=100.0, topDiameter=60.0,
                                                height=80.0, gap=0.0, reference="Mean")
        self.assertTrue(shape.isValid())
        self.assertTrue(shape.Placement.isIdentity())
        self.assertAlmostEqual(shape.Volume, reference.Volume, places=3)
        # The sheet goes through the sketch line (mean surface).
        line = Part.makeLine(placement.multVec(Vector(*p0, 0)),
                             placement.multVec(Vector(*p1, 0)))
        self.assertLess(shape.distToShape(line)[0], 1e-6)

    def test_funnel_has_one_blank_per_segment(self):
        sketch = makeSketch(self.doc, [((30, 0), (30, 40)), ((30, 40), (60, 80))])
        shape = SheetMetalRoll.smCreateRollFromSketch(sketch, thickness=1.5, gap=1.0,
                                                      kfactor=0.5)
        self.assertTrue(shape.isValid())
        faces = rollFaces(shape)
        self.assertEqual(len(faces), 4)
        kinds = sorted(type(shape.getElement(f).Surface).__name__ for f in faces)
        self.assertEqual(kinds, ["Cone", "Cone", "Cylinder", "Cylinder"])
        for name in faces:
            solid, _flat, _t = SheetMetalRoll.unrollShape(shape, name, constantK(0.5))
            self.assertTrue(solid.isValid())

    def test_reversed_turns_the_other_way(self):
        sketch = makeSketch(self.doc, [((50, 0), (50, 80))])
        a = SheetMetalRoll.smCreateRollFromSketch(sketch, thickness=2.0, angle=90.0)
        b = SheetMetalRoll.smCreateRollFromSketch(sketch, thickness=2.0, angle=90.0,
                                                  reversed_=True)
        self.assertAlmostEqual(a.Volume, b.Volume, places=6)
        self.assertGreater(a.BoundBox.ZMax, 40.0)
        self.assertLess(b.BoundBox.ZMin, -40.0)

    def test_bad_profiles(self):
        import Sketcher

        arc = self.doc.addObject("Sketcher::SketchObject", "Arc")
        arc.addGeometry(Part.ArcOfCircle(Part.Circle(Vector(50, 0, 0), Vector(0, 0, 1), 10),
                                         0.0, 1.0), False)
        closed = makeSketch(self.doc, [((40, 0), (60, 0)), ((60, 0), (60, 20)),
                                       ((60, 20), (40, 0))])
        crossing = makeSketch(self.doc, [((-10, 0), (10, 30))])
        self.doc.recompute()
        for sketch in (arc, closed, crossing):
            with self.assertRaises(SheetMetalRoll.RollException):
                SheetMetalRoll.smCreateRollFromSketch(sketch, thickness=1.0)

    def test_feature_from_sketch(self):
        sketch = makeSketch(self.doc, [((40, 0), (40, 50)), ((40, 50), (70, 90))])
        roll = self.doc.addObject("Part::FeaturePython", "Roll")
        SheetMetalRoll.SMRoll(roll)
        roll.Sketch = sketch
        roll.Thickness = 2.0
        roll.Gap = 2.0
        self.doc.recompute()
        self.assertTrue(roll.Shape.isValid())
        self.assertEqual(len(rollFaces(roll.Shape)), 4)
        # Changing the sketch updates the roll.
        volume = roll.Shape.Volume
        sketch.movePoint(0, 1, Vector(45, 0, 0))
        self.doc.recompute()
        self.assertNotAlmostEqual(roll.Shape.Volume, volume, places=1)


class TestRollBends(unittest.TestCase):
    def setUp(self):
        self.doc = FreeCAD.newDocument("RollBendTest")

    def tearDown(self):
        FreeCAD.closeDocument(self.doc.Name)

    def makeRoll(self, lines, radius=1.0, thickness=2.0, gap=1.0):
        sketch = makeSketch(self.doc, lines)
        roll = self.doc.addObject("Part::FeaturePython", "Roll")
        SheetMetalRoll.SMRoll(roll)
        roll.Sketch = sketch
        roll.Thickness = thickness
        roll.Radius = radius
        roll.Gap = gap
        roll.KFactor = 0.4
        self.doc.recompute()
        return roll

    def test_corners_get_bends(self):
        roll = self.makeRoll([((50, 0), (50, 60)), ((50, 60), (60, 60)), ((60, 60), (60, 70))])
        self.assertTrue(roll.Shape.isValid())
        kinds = [type(f.Surface).__name__ for f in roll.Shape.Faces]
        self.assertEqual(kinds.count("Toroid"), 4)
        # Bends are tangent: no sharp edge between a bend and its walls.
        geo = roll.Proxy.getRollGeometry(roll)
        self.assertEqual(sum(1 for b in geo.bends if b is not None), 2)

    def test_radius_too_large(self):
        sketch = makeSketch(self.doc, [((50, 0), (50, 60)), ((50, 60), (53, 60))])
        with self.assertRaises(SheetMetalRoll.RollException):
            SheetMetalRoll.smCreateRollFromSketch(sketch, thickness=2.0, radius=5.0)

    def test_bent_roll_unfolds_to_a_strip(self):
        roll = self.makeRoll([((50, 0), (50, 60)), ((50, 60), (60, 60)), ((60, 60), (60, 70))])
        k = constantK(0.4)
        shape = roll.Shape
        geo = roll.Proxy.getRollGeometry(roll)
        sweep = math.radians(geo.sweep)
        # Straight parts (bend radius 1, thickness 2) and two 90 degree
        # bends with their allowance.
        allowance = math.pi / 2.0 * (1.0 + 0.4 * 2.0)
        faces = rollFaces(shape)
        self.assertEqual(len(faces), 4)
        for name in faces:
            strip = SheetMetalRoll.rollStrip(roll, shape, name, k)
            self.assertIsNotNone(strip)
            straight = sum(b["y1"] - b["y0"] for b in strip.bands if b["kind"] == "L")
            self.assertAlmostEqual(strip.width, straight + 2.0 * allowance, places=9)
            # The length is exact for the band of the selected face.
            band = strip.bands[strip.refBand]
            radius = (band["p0"].x + band["p1"].x) / 2.0
            self.assertAlmostEqual(strip.length, sweep * radius, places=6)
            solid, flat, t, bends = SheetMetalRoll.unrollPart(roll, shape, name, k)
            self.assertTrue(solid.isValid())
            self.assertAlmostEqual(solid.Volume, strip.length * strip.width * 2.0, places=4)
            self.assertEqual(len(bends), 2)
            self.assertAlmostEqual(abs(bends[0][1]), 90.0, places=6)
            self.assertAlmostEqual(flat.BoundBox.XLength, strip.length, places=6)
            # Refold gives the roll back.
            back = SheetMetalRoll.refoldPart(roll, solid, shape, name, k)
            self.assertTrue(back.isValid())
            self.assertAlmostEqual(shape.cut(back).Volume, 0.0, places=4)
            self.assertAlmostEqual(back.cut(shape).Volume, 0.0, places=4)
        # Other faces (seam ends, bends) unfold with the centroid radius.
        plane = next(f"Face{i + 1}" for i, f in enumerate(shape.Faces)
                     if f.Surface.TypeId == "Part::GeomPlane")
        strip = SheetMetalRoll.rollStrip(roll, shape, plane, k)
        self.assertIsNone(strip.refBand)
        roll.UnrollReference = "Neutral centroid"
        self.doc.recompute()
        self.assertAlmostEqual(SheetMetalRoll.rollStrip(roll, shape, faces[0], k).length,
                               strip.length, places=9)

    def test_single_bend_radius(self):
        lines = [((50, 0), (50, 60)), ((50, 60), (60, 60)), ((60, 60), (60, 70))]
        roll = self.makeRoll(lines)
        k = constantK(0.4)
        geo = roll.Proxy.getRollGeometry(roll)
        self.assertEqual([b["radius"] for b in geo.realBends()], [1.0, 1.0])
        faces = geo.bendFaces(roll.Shape)
        self.assertEqual(sorted(faces), [1, 2])
        self.assertEqual([len(f) for f in faces.values()], [2, 2])
        # Bend 2 (the second corner of the sketch) gets its own radius.
        roll.BendRadii = [-1.0, 3.0]
        self.doc.recompute()
        self.assertTrue(roll.Shape.isValid())
        geo = roll.Proxy.getRollGeometry(roll)
        self.assertEqual([(b["number"], b["radius"]) for b in geo.realBends()],
                         [(1, 1.0), (2, 3.0)])
        shape = roll.Shape
        for number, names in geo.bendFaces(shape).items():
            radii = sorted(shape.getElement(n).Surface.MinorRadius for n in names)
            inside = geo.realBends()[number - 1]["radius"]
            self.assertAlmostEqual(radii[0], inside, places=9)
            self.assertAlmostEqual(radii[1], inside + 2.0, places=9)
        # The strip has the allowance of each bend.
        name = rollFaces(shape)[0]
        strip = SheetMetalRoll.rollStrip(roll, shape, name, k)
        straight = sum(b["y1"] - b["y0"] for b in strip.bands if b["kind"] == "L")
        allowance = math.pi / 2.0 * ((1.0 + 0.8) + (3.0 + 0.8))
        self.assertAlmostEqual(strip.width, straight + allowance, places=9)
        solid, _flat, _t, bends = SheetMetalRoll.unrollPart(roll, shape, name, k)
        self.assertTrue(solid.isValid())
        back = SheetMetalRoll.refoldPart(roll, solid, shape, name, k)
        self.assertAlmostEqual(shape.cut(back).Volume, 0.0, places=4)
        self.assertAlmostEqual(back.cut(shape).Volume, 0.0, places=4)
        # The refolded part has real cylinders and tori, so the radius of
        # its faces can be measured.
        kinds = [type(f.Surface).__name__ for f in back.Faces]
        self.assertNotIn("SurfaceOfRevolution", kinds)
        minor = sorted(round(f.Surface.MinorRadius, 6) for f in back.Faces
                       if isinstance(f.Surface, Part.Toroid))
        self.assertEqual(minor, [1.0, 3.0, 3.0, 5.0])
        # Extra entries are ignored; a too large radius is reported.
        roll.BendRadii = [-1.0, 3.0, 7.0]
        self.doc.recompute()
        self.assertTrue(roll.Shape.isValid())
        roll.BendRadii = [20.0]
        with self.assertRaises(SheetMetalRoll.RollException):
            roll.Proxy.getRollGeometry(roll)

    def test_bend_numbers_follow_the_sketch(self):
        # Drawn from the top down: the profile is reversed internally, the
        # bend numbers still count from the first line of the sketch.
        lines = [((60, 70), (60, 60)), ((60, 60), (50, 60)), ((50, 60), (50, 0))]
        roll = self.makeRoll(lines)
        roll.BendRadii = [2.5]
        self.doc.recompute()
        geo = roll.Proxy.getRollGeometry(roll)
        self.assertEqual([(b["number"], b["radius"]) for b in geo.realBends()],
                         [(1, 2.5), (2, 1.0)])
        # Bend 1 is the corner at (60, 60) of the sketch.
        c = geo.realBends()[0]["centre"]
        self.assertGreater(c[0], 55.0)

    def test_unfold_from_the_seam_faces(self):
        k = constantK(0.4)
        for lines in ([((50, 0), (50, 60)), ((50, 60), (60, 60)), ((60, 60), (60, 70))],
                      [((50, 0), (50, 60))]):
            roll = self.makeRoll(lines, gap=10.0)
            shape = roll.Shape
            seams = [f"Face{i + 1}" for i, f in enumerate(shape.Faces)
                     if f.Surface.TypeId == "Part::GeomPlane"
                     and abs(f.Surface.Axis.dot(Vector(0, 1, 0))) < 1e-6]
            sides = set()
            for name in seams:
                strip = SheetMetalRoll.rollStrip(roll, shape, name, k)
                if strip is None or strip.place == "middle":
                    continue
                sides.add(strip.place)
                solid, flat, _t, bends = SheetMetalRoll.unrollPart(roll, shape, name, k)
                # The strip starts at the seam face and goes away from it.
                self.assertAlmostEqual(solid.distToShape(shape.getElement(name))[0], 0.0,
                                       places=6)
                self.assertLess(solid.common(shape).Volume, 0.02 * solid.Volume)
                back = SheetMetalRoll.refoldPart(roll, solid, shape, name, k)
                self.assertAlmostEqual(shape.cut(back).Volume, 0.0, places=4)
                self.assertAlmostEqual(back.cut(shape).Volume, 0.0, places=4)
                # The sketch has the top of the roll up: the bends of the
                # rim are near the top of the strip.
                for line, _angle in bends:
                    self.assertGreater(line.BoundBox.YMin, strip.width / 2.0)
            self.assertEqual(sides, {"start", "end"})

    def test_hole_across_a_bend_of_a_strip(self):
        roll = self.makeRoll([((50, 0), (50, 60)), ((50, 60), (60, 60)), ((60, 60), (60, 70))])
        k = constantK(0.5)
        shape = roll.Shape
        name = rollFaces(shape)[0]
        strip = SheetMetalRoll.rollStrip(roll, shape, name, k)
        solid, _flat, _t, _bends = SheetMetalRoll.unrollPart(roll, shape, name, k)
        bend = next(b for b in strip.bands if b["kind"] == "A")
        centre = strip.toShape().multVec(Vector(0.0, bend["y0"], 0.0))
        normal = strip.toShape().submatrix(3).multVec(Vector(0, 0, 1)).normalize()
        hole = Part.makeCylinder(3.0, 40.0, centre - normal * 20.0, normal)
        edited = solid.cut(hole)
        self.assertAlmostEqual(solid.Volume - edited.Volume, math.pi * 9.0 * 2.0, places=4)
        back = SheetMetalRoll.refoldPart(roll, edited, shape, name, k)
        self.assertTrue(back.isValid())
        self.assertEqual(len(back.Solids), 1)
        self.assertGreater(shape.Volume - back.Volume, 1.0)

    def test_holes_of_a_strip_are_unfolded(self):
        """Holes and notches of a rolled profile show in its strip."""
        roll = self.makeRoll([((50, 0), (50, 60)), ((50, 60), (60, 60)), ((60, 60), (60, 70))])
        k = constantK(0.5)
        shape = roll.Shape
        name = rollFaces(shape)[0]
        strip = SheetMetalRoll.rollStrip(roll, shape, name, k)
        solid, _flat, _t, _bends = SheetMetalRoll.unrollPart(roll, shape, name, k)
        toShape = strip.toShape()
        normal = toShape.submatrix(3).multVec(Vector(0, 0, 1)).normalize()
        bend = next(b for b in strip.bands if b["kind"] == "A")
        hole = Part.makeCylinder(3.0, 40.0, toShape.multVec(Vector(-20.0, bend["y0"], 0.0))
                                 - normal * 20.0, normal)
        notch = Part.makeBox(10.0, 8.0, 40.0, Vector(10.0, -2.0, -20.0))
        notch = notch.transformGeometry(toShape)
        edited = solid.cut([hole, notch]).removeSplitter()
        back = SheetMetalRoll.refoldPart(roll, edited, shape, name, k)
        again, flat, _t, _bends = SheetMetalRoll.unrollPart(roll, back, name, k)
        self.assertTrue(again.isValid())
        self.assertAlmostEqual(again.Volume, edited.Volume, delta=edited.Volume * 1e-4)
        self.assertAlmostEqual(again.common(edited).Volume, edited.Volume,
                               delta=edited.Volume * 1e-4)
        self.assertAlmostEqual(flat.Area, edited.Volume / strip.thickness,
                               delta=flat.Area * 1e-4)

    def test_gap_or_angle_defines_the_roll(self):
        roll = self.makeRoll([((50, 0), (50, 60))], thickness=2.0, gap=3.0)
        neutral = 50.0 + 0.4 * 2.0
        # Seam gap given: the angle is computed.
        self.assertEqual(roll.DefineBy, "Seam gap")
        self.assertAlmostEqual(roll.Angle.Value, 360.0 - math.degrees(3.0 / neutral), places=6)
        self.assertNotIn("Touched", roll.State)
        # Rolled angle given: the gap is computed.
        roll.DefineBy = "Rolled angle"
        roll.Angle = 300.0
        self.doc.recompute()
        self.assertAlmostEqual(roll.Gap.Value, math.radians(60.0) * neutral, places=6)
        self.assertNotIn("Touched", roll.State)
        self.assertAlmostEqual(roll.Proxy.getRollGeometry(roll).sweep, 300.0, places=9)
        # Changing the computed value has no effect.
        roll.Gap = 1.0
        self.doc.recompute()
        self.assertAlmostEqual(roll.Gap.Value, math.radians(60.0) * neutral, places=6)


class TestRefold(unittest.TestCase):
    def roundTrip(self, flatEdit=None, **args):
        shape = SheetMetalRoll.smCreateRoll(**args)
        name = rollFaces(shape)[0]
        flat, _sketch, t = SheetMetalRoll.unrollShape(shape, name, constantK(args["kfactor"]))
        if flatEdit is not None:
            flat = flatEdit(flat)
        refolded = SheetMetalRoll.refoldShape(flat, shape, name, constantK(args["kfactor"]))
        self.assertTrue(refolded.isValid())
        return shape, flat, refolded

    def test_cylinder_round_trip(self):
        shape, _flat, refolded = self.roundTrip(type_="Cylinder", thickness=2.0,
                                                diameter=100.0, height=80.0, gap=1.0,
                                                kfactor=0.4)
        self.assertAlmostEqual(refolded.Volume, shape.Volume, delta=shape.Volume * 1e-6)
        self.assertAlmostEqual(refolded.common(shape).Volume, shape.Volume,
                               delta=shape.Volume * 1e-6)

    def test_cone_round_trip(self):
        for k in (0.3, 0.5):
            shape, _flat, refolded = self.roundTrip(type_="Cone", thickness=2.0,
                                                    diameter=100.0, topDiameter=60.0,
                                                    height=80.0, gap=1.0, kfactor=k)
            self.assertAlmostEqual(refolded.Volume, shape.Volume, delta=shape.Volume * 1e-5)
            self.assertAlmostEqual(refolded.common(shape).Volume, shape.Volume,
                                   delta=shape.Volume * 1e-5)

    def test_hole_made_on_the_flat(self):
        def drill(flat):
            # A hole through the middle of the flat, square to it.
            face = max(flat.Faces, key=lambda f: f.Area)
            centre = face.CenterOfMass
            normal = face.normalAt(0, 0)
            tool = Part.makeCylinder(5.0, 20.0, centre - normal * 10.0, normal)
            return flat.cut(tool)

        shape, flat, refolded = self.roundTrip(flatEdit=drill, type_="Cylinder",
                                               thickness=2.0, diameter=100.0, height=80.0,
                                               gap=1.0, kfactor=0.5)
        self.assertEqual(len(refolded.Faces), len(shape.Faces) + 1)
        # With K = 0.5 the radial hole keeps the area it had on the flat.
        self.assertAlmostEqual(shape.Volume - refolded.Volume, 25.0 * math.pi * 2.0,
                               delta=1e-3)

    def test_slot_with_arcs_made_on_the_flat(self):
        def slot(flat):
            face = max(flat.Faces, key=lambda f: f.Area)
            centre = face.CenterOfMass
            normal = face.normalAt(0, 0)
            # Obround slot 30 x 8, turned 30 degrees in the flat plane.
            side = normal.cross(FreeCAD.Vector(0, 0, 1))
            if side.Length < 1e-6:
                side = normal.cross(FreeCAD.Vector(1, 0, 0))
            side.normalize()
            side = FreeCAD.Rotation(normal, 30).multVec(side)
            other = normal.cross(side)
            base = centre - normal * 10.0
            tool = Part.makeCylinder(4.0, 20.0, base - side * 15.0, normal)
            tool = tool.fuse(Part.makeCylinder(4.0, 20.0, base + side * 15.0, normal))
            box = Part.makePolygon([base - side * 15 - other * 4, base + side * 15 - other * 4,
                                    base + side * 15 + other * 4, base - side * 15 + other * 4,
                                    base - side * 15 - other * 4])
            tool = tool.fuse(Part.Face(box).extrude(normal * 20.0)).removeSplitter()
            return flat.cut(tool)

        shape, _flat, refolded = self.roundTrip(flatEdit=slot, type_="Cylinder",
                                                thickness=2.0, diameter=100.0, height=80.0,
                                                gap=1.0, kfactor=0.5)
        area = 30.0 * 8.0 + math.pi * 16.0
        self.assertAlmostEqual(shape.Volume - refolded.Volume, area * 2.0, delta=1e-3)

    def test_refold_feature(self):
        import SheetMetalUnfoldCmd

        doc = FreeCAD.newDocument("RefoldTest")
        try:
            roll = doc.addObject("Part::FeaturePython", "Roll")
            SheetMetalRoll.SMRoll(roll)
            roll.RollType = "Cone"
            roll.Thickness = 1.5
            doc.recompute()
            unfold = doc.addObject("Part::FeaturePython", "Unfold")
            SheetMetalUnfoldCmd.SMUnfold(unfold, roll, [rollFaces(roll.Shape)[0]])
            unfold.GenerateSketch = False
            unfold.MaterialSheet = "_manual"
            unfold.KFactor = 0.35
            doc.recompute()
            refold = doc.addObject("Part::FeaturePython", "Refold")
            SheetMetalRoll.SMRefold(refold, unfold, unfold)
            doc.recompute()
            self.assertNotIn("Invalid", refold.State)
            self.assertTrue(refold.Shape.isValid())
            self.assertAlmostEqual(refold.Shape.Volume, roll.Shape.Volume,
                                   delta=roll.Shape.Volume * 1e-5)
        finally:
            FreeCAD.closeDocument(doc.Name)

    def test_unfold_and_refold_inside_a_body(self):
        import SheetMetalUnfoldCmd

        doc = FreeCAD.newDocument("BodyRefoldTest")
        try:
            body = doc.addObject("PartDesign::Body", "Body")
            roll = body.newObject("PartDesign::FeaturePython", "Roll")
            SheetMetalRoll.SMRoll(roll)
            roll.Thickness = 2.0
            doc.recompute()
            face = rollFaces(roll.Shape)[0]
            unfold = doc.addObject("Part::FeaturePython", "Unfold")
            SheetMetalUnfoldCmd.SMUnfold(unfold, roll, [face])
            unfold.GenerateSketch = False
            unfold.MaterialSheet = "_manual"
            unfold.KFactor = 0.5
            feature = body.newObject("PartDesign::FeaturePython", "UnfoldFeature")
            SheetMetalRoll.SMUnfoldFeature(feature, face, unfold)
            doc.recompute()
            self.assertIs(body.Tip, feature)
            self.assertIs(feature.BaseFeature, roll)
            self.assertAlmostEqual(feature.Shape.Volume, unfold.Shape.Volume, places=6)
            # A PartDesign hole through the flat, square to it.
            flatFace = max(feature.Shape.Faces, key=lambda f: f.Area)
            normal = flatFace.normalAt(0, 0)
            hole = body.newObject("PartDesign::SubtractiveCylinder", "Hole")
            hole.Radius = 5.0
            hole.Height = 20.0
            hole.AttachmentSupport = None
            hole.Placement = FreeCAD.Placement(flatFace.CenterOfMass - normal * 10.0,
                                               FreeCAD.Rotation(Vector(0, 0, 1), normal))
            doc.recompute()
            self.assertAlmostEqual(feature.Shape.Volume - hole.Shape.Volume,
                                   25.0 * math.pi * 2.0, delta=1e-3)
            # The Unfold shows the hole made on the flat.
            self.assertAlmostEqual(unfold.Shape.Volume, hole.Shape.Volume, delta=1e-3)
            refold = body.newObject("PartDesign::FeaturePython", "Refold")
            SheetMetalRoll.SMRefoldFeature(refold, feature)
            doc.recompute()
            self.assertIs(body.Tip, refold)
            self.assertNotIn("Invalid", refold.State)
            self.assertTrue(refold.Shape.isValid())
            self.assertAlmostEqual(roll.Shape.Volume - refold.Shape.Volume,
                                   25.0 * math.pi * 2.0, delta=1e-3)
        finally:
            FreeCAD.closeDocument(doc.Name)
