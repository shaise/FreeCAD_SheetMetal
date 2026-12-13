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

try:
    import SheetMetalRefold
    from SheetMetalNewUnfolder import BendAllowanceCalculator
except ImportError:  # networkx is missing
    SheetMetalRefold = None


def bracket(t=2.0, r=3.0, a=30.0, b=20.0, w=40.0, angle=90.0):
    """L bracket: base along +X, flange bent up around an axis along Y."""
    th = math.radians(angle)
    ri, ro = r, r + t
    c = Vector(a, 0, ro)

    def p(rad, phi):
        return c + Vector(rad * math.sin(phi), 0, -rad * math.cos(phi))

    tdir = Vector(math.cos(th), 0, math.sin(th))
    edges = [
        Part.makeLine(Vector(0, 0, 0), p(ro, 0)),
        Part.Arc(p(ro, 0), p(ro, th / 2), p(ro, th)).toShape(),
        Part.makeLine(p(ro, th), p(ro, th) + tdir * b),
        Part.makeLine(p(ro, th) + tdir * b, p(ri, th) + tdir * b),
        Part.makeLine(p(ri, th) + tdir * b, p(ri, th)),
        Part.Arc(p(ri, th), p(ri, th / 2), p(ri, 0)).toShape(),
        Part.makeLine(p(ri, 0), Vector(0, 0, t)),
        Part.makeLine(Vector(0, 0, t), Vector(0, 0, 0)),
    ]
    return Part.Face(Part.Wire(edges)).extrude(Vector(0, w, 0))


def planarFaces(shape, min_area=500.0):
    return [f"Face{i + 1}" for i, f in enumerate(shape.Faces)
            if f.Surface.TypeId == "Part::GeomPlane" and f.Area > min_area]


def bottomFace(shape):
    return max((f"Face{i + 1}" for i, f in enumerate(shape.Faces)
                if f.Surface.TypeId == "Part::GeomPlane"
                and f.normalAt(0, 0).z < -1 + 1e-9),
               key=lambda n: shape.getElement(n).Area)


def throughHole(flat, centre, radius):
    normal = Vector(0, 0, 1)
    return Part.makeCylinder(radius, 200.0, centre - normal * 100.0, normal)


def tray(doc, body=None):
    import SheetMetalCmd

    if body is None:
        box = doc.addObject("Part::Box", "Box")
    else:
        box = body.newObject("PartDesign::AdditiveBox", "Box")
    box.Length, box.Width, box.Height = 100.0, 60.0, 2.0
    doc.recompute()
    edges = [f"Edge{i + 1}" for i, e in enumerate(box.Shape.Edges)
             if abs(e.BoundBox.ZMin - 2.0) < 1e-9 and abs(e.BoundBox.ZMax - 2.0) < 1e-9]
    if body is None:
        wall = doc.addObject("Part::FeaturePython", "Wall")
    else:
        wall = body.newObject("PartDesign::FeaturePython", "Wall")
    SheetMetalCmd.SMBendWall(wall, box, edges)
    wall.radius = 2.0
    wall.length = 25.0
    doc.recompute()
    return wall


@unittest.skipIf(SheetMetalRefold is None, "needs networkx")
class TestBendRefold(unittest.TestCase):
    def bac(self, k=0.5):
        return BendAllowanceCalculator.from_single_value(k, "ansi")

    def assertSameSolid(self, a, b):
        self.assertTrue(b.isValid())
        self.assertAlmostEqual(a.cut(b).Volume, 0.0, places=6)
        self.assertAlmostEqual(b.cut(a).Volume, 0.0, places=6)
        self.assertEqual(len(a.Faces), len(b.Faces))

    def test_round_trip_from_every_face(self):
        for angle in (60.0, 90.0, 135.0):
            part = bracket(angle=angle)
            for name in planarFaces(part):
                flat = SheetMetalRefold.unfoldInPlace(part, name, self.bac())
                self.assertAlmostEqual(flat.Volume, part.Volume, places=6)
                back = SheetMetalRefold.refold(flat, part, name, self.bac())
                self.assertSameSolid(part, back)

    def test_round_trip_keeps_placement(self):
        part = bracket()
        part.Placement = FreeCAD.Placement(Vector(10, -5, 7),
                                           FreeCAD.Rotation(Vector(1, 2, 3), 33))
        name = bottomFace(bracket())
        flat = SheetMetalRefold.unfoldInPlace(part, name, self.bac(0.4))
        back = SheetMetalRefold.refold(flat, part, name, self.bac(0.4))
        self.assertSameSolid(SheetMetalRefold.bakedShape(part), back)

    def test_hole_across_the_bend(self):
        part = bracket()
        name = bottomFace(part)
        flat = SheetMetalRefold.unfoldInPlace(part, name, self.bac())
        # The bend starts at x = 30 on the flat; the hole crosses it.
        edited = flat.cut(throughHole(flat, Vector(32.0, 20.0, 0.0), 4.0))
        back = SheetMetalRefold.refold(edited, part, name, self.bac())
        self.assertTrue(back.isValid())
        self.assertEqual(len(back.Solids), 1)
        # At K = 0.5 the neutral surface is the middle one, so the
        # volume taken away is the volume of the flat hole.
        self.assertAlmostEqual(part.Volume - back.Volume, flat.Volume - edited.Volume,
                               delta=1e-4)

    def test_tray_with_holes_and_new_tab(self):
        doc = FreeCAD.newDocument("TrayRefoldTest")
        try:
            shape = tray(doc).Shape
            name = bottomFace(shape)
            for k in (0.5, 0.35):
                flat = SheetMetalRefold.unfoldInPlace(shape, name, self.bac(k))
                self.assertSameSolid(shape, SheetMetalRefold.refold(flat, shape, name,
                                                                     self.bac(k)))
            flat = SheetMetalRefold.unfoldInPlace(shape, name, self.bac())
            bb = flat.BoundBox
            edited = flat.cut(throughHole(flat, Vector(50.0, -1.5, 0.0), 5.0))
            edited = edited.cut(Part.makeBox(30, 6, 10, Vector(35, bb.YMax - 12, -5)))
            edited = edited.fuse(Part.makeBox(10, 10, 2, Vector(bb.XMax, 20, 0))).removeSplitter()
            back = SheetMetalRefold.refold(edited, shape, name, self.bac())
            self.assertTrue(back.isValid())
            self.assertEqual(len(back.Solids), 1)
            self.assertAlmostEqual(back.Volume, shape.Volume - flat.Volume + edited.Volume,
                                   delta=1e-4)
        finally:
            FreeCAD.closeDocument(doc.Name)

    def test_unfold_and_refold_features_in_a_body(self):
        import SheetMetalRoll
        import SheetMetalUnfoldCmd

        doc = FreeCAD.newDocument("BodyBendRefoldTest")
        try:
            body = doc.addObject("PartDesign::Body", "Body")
            wall = tray(doc, body)
            self.assertIs(body.Tip, wall)
            name = bottomFace(wall.Shape)
            unfold = doc.addObject("Part::FeaturePython", "Unfold")
            SheetMetalUnfoldCmd.SMUnfold(unfold, wall, [name])
            unfold.GenerateSketch = False
            unfold.MaterialSheet = "_manual"
            unfold.KFactor = 0.5
            feature = body.newObject("PartDesign::FeaturePython", "UnfoldFeature")
            SheetMetalRoll.SMUnfoldFeature(feature, name, unfold)
            doc.recompute()
            self.assertNotIn("Invalid", feature.State)
            self.assertAlmostEqual(feature.Shape.Volume, wall.Shape.Volume, places=4)
            # A hole on the flat across the front bend.
            hole = body.newObject("PartDesign::SubtractiveCylinder", "Hole")
            hole.Radius = 5.0
            hole.Height = 20.0
            hole.Placement = FreeCAD.Placement(Vector(50.0, -1.5, -10.0), FreeCAD.Rotation())
            doc.recompute()
            removed = feature.Shape.Volume - hole.Shape.Volume
            self.assertGreater(removed, 1.0)
            refold = body.newObject("PartDesign::FeaturePython", "Refold")
            SheetMetalRoll.SMRefoldFeature(refold, feature)
            doc.recompute()
            self.assertIs(body.Tip, refold)
            self.assertNotIn("Invalid", refold.State)
            self.assertTrue(refold.Shape.isValid())
            self.assertAlmostEqual(wall.Shape.Volume - refold.Shape.Volume, removed,
                                   delta=1e-4)
            # The Unfold follows the Body: it now unfolds the refolded
            # part, hole across the bend included.
            self.assertNotIn("Invalid", unfold.State)
            self.assertAlmostEqual(unfold.Shape.Volume, hole.Shape.Volume, delta=0.5)
            # The standalone Refold of the Unfold object gives the bent part.
            standalone = doc.addObject("Part::FeaturePython", "RefoldPart")
            SheetMetalRoll.SMRefold(standalone, unfold, unfold)
            doc.recompute()
            self.assertNotIn("Invalid", standalone.State)
            self.assertAlmostEqual(standalone.Shape.Volume, refold.Shape.Volume, delta=0.5)
        finally:
            FreeCAD.closeDocument(doc.Name)

    def test_unfold_follows_the_body(self):
        import SheetMetalRoll
        import SheetMetalUnfoldCmd

        doc = FreeCAD.newDocument("FollowBodyTest")
        try:
            body = doc.addObject("PartDesign::Body", "Body")
            wall = tray(doc, body)
            name = bottomFace(wall.Shape)
            unfold = doc.addObject("Part::FeaturePython", "Unfold")
            SheetMetalUnfoldCmd.SMUnfold(unfold, wall, [name])
            unfold.GenerateSketch = False
            unfold.MaterialSheet = "_manual"
            unfold.KFactor = 0.5
            doc.recompute()
            self.assertTrue(unfold.FollowBody)
            self.assertAlmostEqual(unfold.Shape.Volume, wall.Shape.Volume, places=4)
            # A hole in the folded part, after the wall.
            hole = body.newObject("PartDesign::SubtractiveCylinder", "Hole")
            hole.Radius = 5.0
            hole.Height = 20.0
            hole.Placement = FreeCAD.Placement(Vector(50.0, 30.0, -10.0), FreeCAD.Rotation())
            doc.recompute()
            self.assertNotIn("Invalid", unfold.State)
            self.assertEqual(SheetMetalRoll.unfoldBase(unfold)[0], hole)
            self.assertAlmostEqual(unfold.Shape.Volume, hole.Shape.Volume, places=4)
            # Unfold feature, a hole on the flat, refold: while the tip is
            # flat the Unfold stays on the folded part, then follows the
            # refold.
            faceName = SheetMetalRoll.unfoldBase(unfold)[1]
            feature = body.newObject("PartDesign::FeaturePython", "UnfoldFeature")
            SheetMetalRoll.SMUnfoldFeature(feature, faceName, unfold)
            flatHole = body.newObject("PartDesign::SubtractiveCylinder", "FlatHole")
            flatHole.Radius = 4.0
            flatHole.Height = 20.0
            flatHole.Placement = FreeCAD.Placement(Vector(20.0, 30.0, -10.0),
                                                   FreeCAD.Rotation())
            doc.recompute()
            self.assertEqual(SheetMetalRoll.unfoldBase(unfold)[0], hole)
            refold = body.newObject("PartDesign::FeaturePython", "Refold")
            SheetMetalRoll.SMRefoldFeature(refold, feature)
            doc.recompute()
            self.assertEqual(SheetMetalRoll.unfoldBase(unfold)[0], refold)
            self.assertAlmostEqual(unfold.Shape.Volume, flatHole.Shape.Volume, delta=1e-4)
            # Without FollowBody the Unfold keeps the selected feature.
            unfold.FollowBody = False
            doc.recompute()
            self.assertAlmostEqual(unfold.Shape.Volume, wall.Shape.Volume, places=4)
        finally:
            FreeCAD.closeDocument(doc.Name)
