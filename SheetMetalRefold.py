# -*- coding: utf-8 -*-
###################################################################################################
#
#  SheetMetalRefold.py
#
#  Copyright 2026 Mijael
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
#  Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301, USA.
#
###################################################################################################

"""Unfold and refold of bent sheet metal parts (V2 unfolder).

``unfoldInPlace`` gives the flat solid lying on the selected face, the
same one the Unfold command makes.  ``refold`` takes that flat after it
was edited (holes, cutouts, extra tabs...) and bends it back: every
planar face of the part carries back its piece of the flat with the
inverse of the unfold transformation, and every bend wraps its strip
of the flat around the bend, with the same bend allowance.
"""

import FreeCAD
import Part
from FreeCAD import Matrix, Placement, Vector

import SheetMetalNewUnfolder as V2
from SheetMetalRoll import RollException, wrapFlatFace

# Small growth of the pieces cut from the flat across the thickness, so
# that the flat faces are inside them.
_SLAB_MARGIN = 1e-3


class _ShapeHolder:
    """Stand-in for a document object, for getUnfold()."""

    def __init__(self, shape):
        self.Shape = shape
        self.Placement = Placement()


def bakedShape(shape):
    """Copy of ``shape`` with its placement moved into the geometry."""
    shp = shape.copy()
    matrix = shp.Placement.toMatrix()
    shp.Placement = Placement()
    shp.transformShape(matrix, True)
    return shp


def unfoldInPlace(shape, faceName, bac, face_transforms=None):
    """Flat solid of ``shape`` lying on its face ``faceName``."""
    shp = bakedShape(shape)
    _face, flat, _lines, _normal, _bends = V2.getUnfold(
        bac, _ShapeHolder(shp), faceName, face_transforms)
    return flat


class _BendMapping:
    """Wraps the flat strip of a bend around the bend.

    Coordinates are those of the bend's alignment frame (see
    SheetMetalNewUnfolder.compute_unbend_transform): the bend starts at
    y = 0 and runs along +y, its axis is parallel to x and the unfolded
    face is z = 0 with the material below.  ``x`` and ``y`` of the flat
    become the axial and angular parameters of a cylinder.
    """

    isCone = False

    def __init__(self, radius, neutral_radius, up):
        self.radius = radius
        self.neutralRadius0 = neutral_radius
        self.up = up

    def inverse(self, x, y):
        return (y / self.neutralRadius0, x if self.up else -x)

    def offsetSurface(self, h):
        surface = Part.Cylinder()
        surface.Radius = self.neutralRadius0 + h
        if self.up:
            # Centre above the face, the face is the inside of the bend.
            axis, xdir, centre = Vector(1, 0, 0), Vector(0, 0, -1), Vector(0, 0, self.radius)
        else:
            axis, xdir, centre = Vector(-1, 0, 0), Vector(0, 0, 1), Vector(0, 0, -self.radius)
        ydir = axis.cross(xdir)
        # fmt: off
        matrix = Matrix(
            xdir.x, ydir.x, axis.x, centre.x,
            xdir.y, ydir.y, axis.y, centre.y,
            xdir.z, ydir.z, axis.z, centre.z,
            0, 0, 0, 1,
        )
        # fmt: on
        surface.transform(matrix)
        return surface


def _sheetFaces(solid, plane_z):
    """Faces of the section of ``solid`` at z = plane_z."""
    wires = solid.slice(Vector(0, 0, 1), plane_z)
    if not wires:
        return []
    section = Part.makeFace(wires, "Part::FaceMakerBullseye")
    return section.Faces


def _common(a, b):
    result = a.common(b)
    return [s for s in result.Solids if s.Volume > 1e-9]


def refold(flatShape, bentShape, faceName, bac):
    """Bend an edited flat of ``bentShape`` back.

    ``flatShape`` must lie where unfoldInPlace() puts the flat of the
    face ``faceName`` of ``bentShape``.  Material added outside the
    original flat follows the planar face it touches.
    """
    shp = bakedShape(bentShape)
    transforms = {}
    _face, _flat, _lines, root_normal, _bends = V2.getUnfold(
        bac, _ShapeHolder(shp), faceName, transforms)
    root_index = _rootIndex(shp, faceName)
    thickness = V2.EstimateThickness.using_best_method(shp, root_index)
    normal = Vector(root_normal).normalize()
    flat = bakedShape(flatShape)
    margin = _SLAB_MARGIN
    pieces = []
    regions = []
    planar = []
    for index, data in transforms.items():
        face = shp.Faces[index]
        to_flat = data["matrix"]
        if face.Surface.TypeId == "Part::GeomCylinder" and data["alignment"] is not None:
            frame = to_flat.multiply(data["alignment"])
            umin, umax, vmin, vmax = face.ParameterRange
            angle = umax - umin
            radius = face.Surface.Radius
            direction = V2.BendDirection.from_face(face)
            allowance = bac.get_bend_allowance(direction, radius, thickness, angle)
            kfactor = bac.get_k_factor(radius, thickness)
            up = direction == V2.BendDirection.UP
            strip = Part.makeBox(vmax - vmin, allowance, thickness + 2 * margin,
                                 Vector(0, 0, -thickness - margin))
            region = strip.transformed(frame)
            regions.append(region)
            neutral = allowance / angle
            plane_z = (radius - neutral) if up else (neutral - radius)
            mapping = _BendMapping(radius, neutral, up)
            for solid in _common(flat, region):
                local = solid.transformed(frame.inverse())
                for section in _sheetFaces(local, plane_z):
                    wrapped = wrapFlatFace(section, mapping, -kfactor * thickness,
                                           (1.0 - kfactor) * thickness)
                    pieces.append(wrapped.transformed(data["alignment"]))
        elif face.Surface.TypeId == "Part::GeomPlane":
            region = face.transformed(to_flat).translated(normal * margin).extrude(
                normal * -(thickness + 2 * margin))
            regions.append(region)
            planar.append((region, to_flat))
            back = to_flat.inverse()
            pieces.extend(s.transformed(back) for s in _common(flat, region))
        else:
            raise RollException(
                f"Face{index + 1} can not be refolded: only planar faces and "
                "cylindrical bends are supported")
    if not pieces:
        raise RollException("The flat shape does not lie on the unfolded sheet")
    # Material outside the original flat (new tabs...) follows the
    # nearest planar face.
    if planar:
        extra = flat.cut(Part.makeCompound(regions))
        for solid in extra.Solids:
            if solid.Volume < 1e-6:
                continue
            region, to_flat = min(planar, key=lambda p: solid.distToShape(p[0])[0])
            pieces.append(solid.transformed(to_flat.inverse()))
    if len(pieces) == 1:
        result = pieces[0]
    else:
        result = pieces[0].fuse(pieces[1:], 1e-6)
    result = result.removeSplitter()
    if len(result.Solids) == 1:
        import SheetMetalRoll

        return SheetMetalRoll.restoreSplitEdges(result.Solids[0], shp)
    return result


def _rootIndex(shp, faceName):
    if hasattr(shp, "findSubShape"):
        return shp.findSubShape(shp.getElement(faceName))[1] - 1
    return int(faceName[4:]) - 1


def bendAllowance(settings, shape, faceName):
    """BendAllowanceCalculator from the K-factor settings of an Unfold
    (KFactor, KFactorStandard, MaterialSheet)."""
    bac_class = V2.BendAllowanceCalculator
    sheet_name = settings.MaterialSheet
    if sheet_name in ("_manual", "_none"):
        return bac_class.from_single_value(settings.KFactor, settings.KFactorStandard)
    if sheet_name.startswith("csv_"):
        import SheetMetalLookup

        shp = bakedShape(shape)
        thickness = V2.EstimateThickness.using_best_method(shp, _rootIndex(shp, faceName))
        kfactor = SheetMetalLookup.get_k_factor_from_csv(sheet_name, thickness)
        return bac_class.from_single_value(kfactor, settings.KFactorStandard)
    doc = settings.Document
    sheet = doc.getObject(sheet_name)
    if sheet is None:
        sheets = doc.getObjectsByLabel(sheet_name)
        if not sheets:
            raise RollException(f"Material definition sheet {sheet_name} not found")
        sheet = sheets[0]
    return bac_class.from_spreadsheet(sheet)
