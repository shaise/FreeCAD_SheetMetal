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
