# #######################################################################
#
#  This program is free software; you can redistribute it and/or
#  modify it under the terms of the GNU Lesser General Public License
#  as published by the Free Software Foundation; either version 2.1 of
#  the License, or (at your option) any later version.
#
# #######################################################################

import contextlib
import glob
import inspect
import itertools
import logging
import math
import re
import os
import platform
import tempfile
import textwrap
import time
import traceback
import unittest

try:
    import resource
except ImportError:  # Windows.
    resource = None

import FreeCAD
import Part

import SheetMetalTools
from SheetMetalCornerReliefCmd import SMCorner, SMCornerRelief, _splitLeft, smCornerR

Vector = FreeCAD.Vector

# Log file with details of every test, kept after the run for later inspection.
# Overwritten on each run. Override the location with the SM_TEST_LOG environment variable.
LOG_PATH = os.environ.get(
    "SM_TEST_LOG",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "testCornerRelief.log"))
log = logging.getLogger("SMTests.testCornerRelief")
# FreeCAD files with the shapes of failed tests. Emptied at the start of each run.
# Override the location with the SM_TEST_FAILED_DIR environment variable.
FAILED_DIR = os.environ.get(
    "SM_TEST_FAILED_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "failed"))


# True: save a picture of the end result of every (sub)test in RESULTS_DIR as
# <number>_<test>__<case>.png, before (top row) and after the relief (bottom row), seen from
# outside the corner, inside, below, the top and the bottom, with the settings used.
# On by default; set it to False for faster runs when the pictures are not needed.
RENDER_RESULTS = True
# Emptied at the start of each run. Override the location with SM_TEST_RESULTS_DIR.
RESULTS_DIR = os.environ.get(
    "SM_TEST_RESULTS_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "results"))
# Set by runParallel.py, whose processes share the folder: temporary name prefix ("t23-" for
# test 23) until it numbers the pictures of all tests at the end. It empties the folder.
_picturePrefix = os.environ.get("SM_TEST_PICTURE_PREFIX", "")
# Numbers the pictures in the order they are made.
_pictureNumbers = itertools.count(1)


def _setupLog():
    if getattr(log, "smConfigured", False):
        return
    log.setLevel(logging.DEBUG)
    log.propagate = False
    handler = logging.FileHandler(LOG_PATH, mode="w", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-5s %(message)s"))
    log.addHandler(handler)
    # Diagnostics from the corner relief code itself go to the same file.
    codeLog = logging.getLogger("SheetMetal.CornerRelief")
    codeLog.setLevel(logging.DEBUG)
    codeLog.propagate = False
    codeLog.addHandler(handler)
    log.smConfigured = True
    os.makedirs(FAILED_DIR, exist_ok=True)
    for old in glob.glob(os.path.join(FAILED_DIR, "*.FCStd")):
        os.remove(old)
    if os.path.isdir(RESULTS_DIR) and not _picturePrefix:
        for old in glob.glob(os.path.join(RESULTS_DIR, "*.png")):
            os.remove(old)
    log.info("FreeCAD files of failed tests go to %s", FAILED_DIR)
    if RENDER_RESULTS:
        os.makedirs(RESULTS_DIR, exist_ok=True)
        log.info("Pictures of the results go to %s", RESULTS_DIR)
    log.info("STEP round trip of test parts: %s",
             "on" if os.environ.get("SM_TEST_STEP", "0") == "1" else "off")
    log.info("FreeCAD %s | Python %s | %s", ".".join(FreeCAD.Version()[:3]),
             platform.python_version(), platform.platform())
    try:
        import SheetMetalUnfoldCmd
        log.info("New unfolder available: %s", SheetMetalUnfoldCmd.NewUnfolderAvailable)
    except Exception:
        log.exception("Could not import SheetMetalUnfoldCmd")


def _peakMemory():
    if resource is None:
        return "n/a"
    return "%.0f MB" % (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0)


def _fmt(vec):
    return "(%.4f, %.4f, %.4f)" % (vec.x, vec.y, vec.z)


def _logShape(label, shape):
    log.debug("  %s: valid=%s solids=%d faces=%d volume=%.6f", label, shape.isValid(),
              len(shape.Solids), len(shape.Faces), shape.Volume)


def _logCorner(corner):
    log.debug("  corner point=%s face normal=%s thickness=%.4f", _fmt(corner.cornerPoint),
              _fmt(corner.faceNormal), corner.thk)
    for number, leg in enumerate(corner.legs, 1):
        log.debug("  leg%d: along bend=%s toward bend=%s far=%.4f clean=%s", number,
                  _fmt(leg.alongBend), _fmt(leg.towardBend), leg.far,
                  "%.4f" % leg.clean if leg.clean is not None else None)
        if leg.flangeNormal is not None:
            log.debug("        flange normal=%s flange dir=%s seam out=%s", _fmt(leg.flangeNormal),
                      _fmt(leg.flangeDir), _fmt(leg.seamOut) if leg.seamOut else None)
    if getattr(corner, "seamDir", None) is not None:
        log.debug("  seam dir=%s gap=%s overlap=%s", _fmt(corner.seamDir),
                  getattr(corner, "gap", None), getattr(corner, "overlap", None))


def _justified(relief, error):
    """Relief errors that are right for the corner, not bugs."""
    reasons = []
    if "Weld" in relief:
        # No flange reaches past the corner (with the miter: a large gap on sharp bends).
        reasons += ["At least 1 gap is needed", "Nothing to weld: the miter gap"]
    if any(reason in str(error) for reason in reasons):
        log.info("  %s not possible here: %s", relief, error)
        return True
    return False


def _flangePlanes(shape, corner, leg):
    """(point, normal) of the flange faces of `leg`: the planar faces, other than the
    flat face, next to the straight edges of its bend faces."""
    bend = leg.cyl.Surface
    planes = []
    for face in shape.Faces:
        surface = face.Surface
        if (not isinstance(surface, Part.Cylinder)
                or abs(abs(surface.Axis.dot(bend.Axis)) - 1) > 1e-6
                or (surface.Center - bend.Center).cross(bend.Axis).Length > 1e-4):
            continue
        for edge in face.Edges:
            if not isinstance(edge.Curve, Part.Line):
                continue
            for neighbour in shape.ancestorsOfType(edge, Part.Face):
                plane = neighbour.Surface
                if (isinstance(plane, Part.Plane)
                        and abs(plane.Axis.dot(corner.faceNormal)) < 1 - 1e-6
                        and not any(abs(abs(plane.Axis.dot(normal)) - 1) < 1e-6
                                    and abs((plane.Position - point).dot(normal)) < 1e-6
                                    for point, normal in planes)):
                    planes.append((plane.Position, plane.Axis))
    return planes


def _slab(point, normal, thickness, size):
    """Box `thickness` thick centred on the plane (point, normal), `size` wide."""
    normal = Vector(normal).normalize()
    side1 = normal.cross(Vector(1, 0, 0) if abs(normal.x) < 0.9 else Vector(0, 1, 0))
    side1.normalize()
    side2 = normal.cross(side1)
    corners = [point + side1 * sign1 * size + side2 * sign2 * size - normal * thickness / 2
               for sign1, sign2 in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
    return Part.Face(Part.makePolygon(corners + [corners[0]])).extrude(normal * thickness)


def _shapeDifference(first, second):
    """Volume of the material in one shape and not in the other, or 0 if they are the
    same shape. Booleans between two identical solids are unreliable: the cut can return
    the whole solid. So when the cuts say they differ, the shapes still count as the same
    if their volume, area and centre of mass agree and every vertex of each lies on the
    other's boundary (extra edges from a different face split are allowed)."""
    try:
        difference = sum(0.0 if piece.isNull() else piece.Volume
                         for piece in (first.cut(second), second.cut(first)))
    except ValueError:
        # "Null shape": the boolean gives up on some nearly equal shapes. They count as equal
        # but for their volumes if every vertex of each lies on the other's boundary.
        for shape, other in ((first, second), (second, first)):
            boundary = Part.makeCompound(other.Faces)
            if any(boundary.distToShape(vertex)[0] > 1e-3 for vertex in shape.Vertexes):
                raise
        return abs(first.Volume - second.Volume)
    if difference < 1e-4:
        return difference
    tolerance = 1e-5
    if (abs(first.Volume - second.Volume) > 1e-6 * max(first.Volume, 1.0)
            or abs(first.Area - second.Area) > 1e-6 * max(first.Area, 1.0)
            or (getattr(first, "CenterOfMass", first.BoundBox.Center)
                - getattr(second, "CenterOfMass", second.BoundBox.Center)).Length > tolerance):
        return difference
    for shape, other in ((first, second), (second, first)):
        boundary = Part.makeCompound(other.Faces)
        if any(boundary.distToShape(vertex)[0] > tolerance for vertex in shape.Vertexes):
            return difference
    log.debug("  shapes are the same (the cut between them failed: %.6f)", difference)
    return 0.0


def _facesOnPlane(shape, point, normal):
    """Planar faces of `shape` lying in the plane through `point` with `normal`."""
    return [face for face in shape.Faces
            if isinstance(face.Surface, Part.Plane)
            and abs(abs(face.Surface.Axis.dot(normal)) - 1) < 1e-6
            and abs((face.CenterOfMass - point).dot(normal)) < 1e-5]


_setupLog()


class _LoggedTestCase(unittest.TestCase):
    """Writes start/end, duration, memory and every failure traceback to LOG_PATH."""

    def run(self, result=None):
        if result is None:
            result = self.defaultTestResult()
        counts = (len(result.failures), len(result.errors), len(result.skipped))
        log.info("START %s", self.id())
        start = time.time()
        try:
            return super().run(result)
        finally:
            for kind, items, count in (("FAIL", result.failures, counts[0]),
                                       ("ERROR", result.errors, counts[1])):
                for test, tracebackText in items[count:]:
                    log.error("%s %s\n%s", kind, test.id(), tracebackText)
            for test, reason in result.skipped[counts[2]:]:
                log.warning("SKIP %s: %s", test.id(), reason)
            log.info("END %s (%.1f s, peak memory %s)", self.id(), time.time() - start,
                     _peakMemory())

    @contextlib.contextmanager
    def _artifacts(self, label):
        """Collect shapes of a (sub)test; if it fails, save them as a FreeCAD file.

        Yields a dict: put the shapes worth seeing in it (input, results, ...). The
        intermediate shapes of miters inside the block are added automatically.
        """
        import SheetMetalCornerReliefCmd
        keep = {}
        seen = {}

        def sink(shape, name):
            seen[name] = seen.get(name, 0) + 1
            key = "debug_" + name + ("" if seen[name] == 1 else "_%d" % seen[name])
            keep[key] = shape.copy()

        corners = []
        made = []       # (shape, settings) of every corner made, for the pictures.
        init, build, relieved = SMCorner.__init__, SMCorner.build, SMCorner.buildRelieved
        failure = None
        makeRelief = SheetMetalCornerReliefCmd.smCornerR
        if RENDER_RESULTS:
            def recorded(corner, *args, **kwargs):
                init(corner, *args, **kwargs)
                corners.append(corner)

            def recordedBuild(corner, gap=0.0, overlap="None", closed=False):
                shape = build(corner, gap, overlap, closed)
                made.append((shape, {"reliefsketch": "None", "miter": True, "miterGap": gap,
                                     "miterOverlap": overlap, "refine": corner.refine}))
                return shape

            def recordedRelieved(corner, gap, overlap, relief, size, ratio, kfactor, *args,
                                 **kwargs):
                shape = relieved(corner, gap, overlap, relief, size, ratio, kfactor, *args,
                                 **kwargs)
                # Called by a test itself, it takes sizes that `smCornerR` refuses.
                made.append((shape, {"reliefsketch": relief, "size": size, "ratio": ratio,
                                     "kfactor": kfactor, "miter": True, "miterGap": gap,
                                     "miterOverlap": overlap, "refine": corner.refine,
                                     "smallest": corner.smallestSize(relief, kfactor)}))
                return shape

            def recordedRelief(*args, **kwargs):
                shape = makeRelief(*args, **kwargs)
                settings = inspect.signature(makeRelief).bind(*args, **kwargs)
                settings.apply_defaults()
                made.append((shape, settings.arguments))
                return shape

            SMCorner.__init__, SMCorner.build = recorded, recordedBuild
            SMCorner.buildRelieved = recordedRelieved
            # Both the feature and the tests (imported by name) call it.
            SheetMetalCornerReliefCmd.smCornerR = globals()["smCornerR"] = recordedRelief
        previous = SheetMetalCornerReliefCmd._debugSink
        SheetMetalCornerReliefCmd._debugSink = sink
        try:
            yield keep
        except unittest.SkipTest:
            raise
        except BaseException as exc:
            failure = exc
            self._saveShapes(label, keep, exc)
            raise
        finally:
            SheetMetalCornerReliefCmd._debugSink = previous
            SMCorner.__init__, SMCorner.build = init, build
            SMCorner.buildRelieved = relieved
            SheetMetalCornerReliefCmd.smCornerR = globals()["smCornerR"] = makeRelief
            if RENDER_RESULTS:
                self._saveImages(label, keep, corners, made, failure)

    def _fileName(self, label):
        return re.sub(r"[^A-Za-z0-9_.-]+", "_", "%s__%s" % (self._testMethodName, label))

    @staticmethod
    def _settingsText(shape, corner, made):
        """Short lines for the picture of `shape`: the part and the settings it was made
        with (`made`: the corners made in the test), and whether its size is one that FreeCAD
        refuses."""
        parts = []
        if corner is not None:
            legs = [leg for leg in corner.legs if leg.cyl is not None]
            for leg in legs:
                if leg.innerRadius is None:     # Not needed for the relief so far.
                    corner._flange(leg)
            base = math.degrees(corner.legs[0].alongBend.getAngle(corner.legs[1].alongBend))
            parts.append("%s corner %g°, bends %s, radius %s, thickness %g" % (
                "Inside" if corner.inside else "Outside",
                round(360.0 - base if corner.inside else base, 1),
                " / ".join("%g°" % round(math.degrees(leg.bendAngle), 1)
                           for leg in legs if leg.bendAngle is not None),
                " / ".join(sorted({"%g" % round(leg.innerRadius, 3) for leg in legs})),
                round(corner.thk, 3)))
        settings = next((settings for result, settings in reversed(made)
                         if result.isSame(shape) or result.isPartner(shape)),
                        made[-1][1] if made else None)
        if settings is None:
            return ["   |   ".join(parts)] if parts else []
        relief = settings["reliefsketch"]
        if relief == "None":
            text = "No relief"
        elif relief in ("Circle", "Square", "Weld"):
            text = "%s, size %g" % (relief, settings["size"])
        elif relief.endswith("-Scaled"):
            text = "%s, ratio %g" % (relief, settings["ratio"])
        else:
            text = relief
        if relief != "None":
            text += ", k %g" % settings["kfactor"]
        parts.append(text)
        if settings["miter"]:
            text = "Miter, gap %g" % settings["miterGap"]
            if settings["miterOverlap"] != "None":
                text += ", overlap " + settings["miterOverlap"]
            parts.append(text)
        else:
            parts.append("Miter off")
        if not settings["refine"]:
            parts.append("Refine off")
        lines = ["   |   ".join(parts)]
        if settings.get("size", 0.0) < settings.get("smallest", 0.0) - 1e-6:
            lines.append(("Too small on purpose: an error in FreeCAD (smallest %.2f)"
                          % (math.ceil(settings["smallest"] * 100.0 - 1e-6) / 100.0),
                          (190, 100, 0)))
        return lines

    def _verdictText(self, failure):
        """Short lines for a picture: whether the checks of this (sub)test passed, with what
        the test is for (the first sentence of its description, or the beginning of it)."""
        purpose = re.sub(r"\s*\([^)]*\)", "", " ".join((self._testMethodDoc or "").split()))
        purpose = re.split(r"\.(?:\s|$)", purpose)[0]
        if len(purpose) > 110:
            cut = max(purpose.rfind(mark, 30, 110) for mark in (", ", ": ", "; ", " ("))
            purpose = purpose[:cut] if cut > 0 else textwrap.shorten(purpose, 110,
                                                                     placeholder=" ...")
        purpose = "   " + purpose if purpose else ""
        if failure is None:
            return [("PASSED" + purpose, (20, 130, 60))]
        reason = " ".join(str(failure).split()) or type(failure).__name__
        return [("FAILED" + purpose, (200, 30, 30)),
                (textwrap.shorten(reason, 140, placeholder=" ..."), (200, 30, 30))]

    def _saveImages(self, label, shapes, corners, made, failure=None):
        """Pictures of the end results among the `_artifacts` shapes, with the verdict:
        `failure` is the exception that ended the (sub)test, None if it passed. Failed before
        there was a result: a picture of the part it started from."""
        names = [name for name in shapes
                 if name in ("result", "top", "bottom", "lower", "upper")
                 or re.fullmatch(r"result\d+|upper\d+", name)]
        if failure is not None and not names and "input" in shapes:
            names = ["input"]
        # The corner to look at: on hats and boxes the base corner, not the upper one.
        corner = max(corners, default=None, key=lambda corner: min(
            leg.flat.Area for leg in corner.legs))
        # The part without the relief: the first corner was made on it.
        before = shapes.get("input") or (corners[0].shape if corners else None)
        for name in names:
            path = os.path.join(RESULTS_DIR, "%s%03d_%s%s.png" % (
                _picturePrefix, next(_pictureNumbers), self._fileName(label),
                "" if name == "result" else "_" + name))
            try:
                from SMTests import shapeImage
                width = None
                if corner is not None:
                    width = max(12.0, 5.0 * (corner.thk + corner.legs[0].cyl.Surface.Radius))
                shapeImage.saveCorner(shapes[name], path, corner, width,
                                      before=None if name == "input" else before,
                                      text=([shapeImage.titleOf(path)] + self._verdictText(failure)
                                            + self._settingsText(shapes[name], corner, made)))
            except Exception:
                log.error("Could not save %s\n%s", path, traceback.format_exc())

    def _saveShapes(self, label, shapes, exc):
        path = os.path.join(FAILED_DIR, self._fileName(label) + ".FCStd")
        try:
            doc = FreeCAD.newDocument("FailedTest")
            try:
                doc.Comment = "%s: %s" % (type(exc).__name__, exc)
            except Exception:
                pass
            for key, shape in shapes.items():
                if shape is None or shape.isNull():
                    continue
                obj = doc.addObject("Part::Feature", re.sub(r"\W", "_", key))
                obj.Label = key
                obj.Shape = shape
            doc.recompute()
            doc.saveAs(path)
            FreeCAD.closeDocument(doc.Name)
            log.error("Shapes of the failure saved to %s", path)
        except Exception:
            log.error("Could not save %s\n%s", path, traceback.format_exc())

    def _build(self, corner, *args, label="", **options):
        """corner.build(*args), logged."""
        log.debug("build%s %s %s", args, options or "", label)
        try:
            result = corner.build(*args, **options)
        except Exception:
            log.error("build%s failed\n%s", args, traceback.format_exc())
            _logCorner(corner)
            raise
        _logCorner(corner)
        _logShape("result", result)
        return result

    def _checkMiter(self, shape, corner, result, keep, symmetric=True):
        """Checks every mitered corner must pass.

        Valid, one solid; nothing removed outside the replaced region (beyond the clean
        sections); the bend edges end at the corner (at their first cut plane). The
        flanges are cut square (perpendicular to the flange) at their end planes and, on
        outside corners, the bends square to their bend edge at the corner point
        (`_checkEnds`). Inside corner, open, gap 0, `symmetric` legs (same bend): the
        bends' cut faces match on the miter plane, so no face is left on it. With a gap:
        no material is left in the gap.
        """
        self.assertTrue(result.isValid(), "invalid result")
        sheets = [solid for solid in result.Solids if not any(
            solid.isSame(other) for other in corner.others)]
        self.assertEqual(len(sheets), 1, "sheet is not one solid")
        # Cut only with the (box-like) corner region: booleans between two almost
        # identical solids are unreliable.
        region = corner._cornerRegion()
        before = shape.cut(region).Volume
        after = result.cut(region).Volume
        log.debug("  volume outside the replaced region: %.6f before, %.6f after",
                  before, after)
        self.assertGreater(after, before - 1e-4, "material removed outside the corner")
        corner.bendEdges(result)
        self._checkEnds(corner, result)
        if corner.gap > 0:
            self._checkGap(corner, result, keep)
        elif symmetric and corner.inside and corner.overlapIndex(corner.overlap) is None:
            planePoint, planeNormal = corner.miterPlane()
            open_faces = _facesOnPlane(result, planePoint, planeNormal)
            for number, face in enumerate(open_faces, 1):
                keep["open_face_%d" % number] = face
            self.assertFalse(open_faces, "%d face(s) left on the miter plane: the legs do "
                             "not meet there" % len(open_faces))

    def _checkEnds(self, corner, result):
        """Each flange ends in a face on its end plane, perpendicular to the flange
        (a cut square to the sheet, as from the flat pattern). Not for the overlapped
        flange without a gap: its end lies against the other flange."""
        cover = corner.overlapIndex(corner.overlap)
        for index, leg in enumerate(corner.legs):
            if cover is not None and index != cover and corner.gap <= 0:
                continue
            planePoint, planeNormal = corner.endPlane(index, corner.gap, corner.overlap)
            self.assertLess(abs(planeNormal.dot(leg.flangeNormal)), 1e-9,
                            "flange %d end not square to the flange" % (index + 1))
            self.assertTrue(_facesOnPlane(result, planePoint, planeNormal),
                            "flange %d not cut at its end plane" % (index + 1))
        if cover is not None:
            self._checkOverlapDistance(corner, cover)
        if not corner.inside:
            for index in range(2):
                planePoint, planeNormal = corner.bendEndPlane(index)
                self.assertTrue(_facesOnPlane(result, planePoint, planeNormal),
                                "bend %d does not end square at the corner point" % (index + 1))

    def _checkOverlapDistance(self, corner, cover):
        """The overlapped flange ends exactly the gap from the overlapping one, at any
        angle between them (across the seam, the flanges cut at their end planes)."""
        sections = []
        for index, leg in enumerate(corner.legs):
            point, normal = corner.endPlane(index, corner.gap, corner.overlap)
            point = point - corner.seamDir * (point - corner.cornerPoint).dot(corner.seamDir)
            across = leg.seamOut * corner.thk
            back = normal * -50.0
            sections.append(Part.Face(Part.makePolygon(
                [point, point + back, point + back + across, point + across, point])))
        self.assertLess(sections[0].common(sections[1]).Area, 1e-6, "the flanges overlap")
        self.assertAlmostEqual(sections[0].distToShape(sections[1])[0], corner.gap, places=5,
                               msg="flange %d does not end at the gap from the other"
                               % (2 - cover))

    def _checkGap(self, corner, result, keep, weld=False):
        """No flange material in the gap near the corner (in the replaced region). Open
        corner: the slab of the gap width around the plane between the flanges, within
        the flanges (the bends end at the corner point, where they meet the flat face).
        Overlap: between the end of the overlapped flange and the other one (its inside
        and its end), across the overlapped flange.

        Outside corners: only the flanges themselves, from where they leave the bend (the
        tangent line) on. The bends end square at the corner point and do not meet, so
        near the corner a bend (and a weld tab bent onto it) lies partly in the plane of
        its flange and, with a wide gap or a slanted seam, in the gap slab: that is bend
        material, not flange material left in the gap. The flange slabs are planes without
        side bounds, so on sharp bends (e.g. 160 degrees on an obtuse base) one flange's
        plane runs through the end of the other leg's bend: the bends (their ring between
        the inner and outer radius, up to the tangent line) are left out too.

        Inside corners: the bends are checked as well, except with `weld`: the weld tabs
        run on into the gap at the bends, only the flanges stay apart."""
        from SheetMetalCornerReliefCmd import _halfSpace
        gap = corner.gap
        flangesOnly = weld or not corner.inside
        size = result.BoundBox.DiagonalLength
        cover = corner.overlapIndex(corner.overlap)

        def bend(leg):
            axis = Vector(leg.cyl.Surface.Axis).normalize()
            center = leg.cyl.Surface.Center
            center = center + axis * (corner.cornerPoint - center).dot(axis) - axis * size
            ring = Part.makeCylinder(leg.innerRadius + corner.thk + 1e-3, 2.0 * size, center,
                                     axis).cut(
                Part.makeCylinder(max(leg.innerRadius - 1e-3, 1e-3), 2.0 * size, center, axis))
            return ring.common(_halfSpace(leg.tangent, leg.flangeDir, 2.0 * size))

        def flange(leg):
            solid = _slab(leg.seamInner + leg.seamOut * (corner.thk / 2.0), leg.seamOut,
                          corner.thk - 2e-3, size)
            if flangesOnly:
                solid = solid.common(_halfSpace(leg.tangent + leg.flangeDir * 1e-3,
                                                -leg.flangeDir, 2.0 * size))
            return solid

        if cover is None:
            planePoint, planeNormal = corner.seamPlane()
            flanges = [flange(leg) for leg in corner.legs]
            slab = _slab(planePoint, planeNormal, gap - 2e-3, size).common(
                flanges[0].fuse(flanges[1]))
        else:
            covering, covered = corner.legs[cover], corner.legs[1 - cover]
            # Along the inside of the covering flange up to its end, and past its end.
            endPoint, endNormal = corner.endPlane(cover, gap, corner.overlap)
            beside = _slab(covering.seamInner - covering.seamOut * (gap / 2.0),
                           covering.seamOut, gap - 2e-3, size).common(
                _halfSpace(endPoint, endNormal, 2.0 * size))
            past = _slab(endPoint + endNormal * (gap / 2.0), endNormal, gap - 2e-3,
                         size).common(_slab(
                             covering.seamInner + covering.seamOut * (corner.thk / 2.0),
                             covering.seamOut, corner.thk, size))
            slab = beside.fuse(past).common(flange(covered))
        inGap = result.common(slab).common(corner._cornerRegion()).cut(
            corner.flatSheet(size))
        if flangesOnly and inGap.Volume > 1e-6:
            inGap = inGap.cut([bend(leg) for leg in corner.legs])
        log.debug("  material in the gap: %.6g", inGap.Volume)
        if inGap.Volume > 1e-6:
            keep["material_in_gap"] = inGap
        self.assertLess(inGap.Volume, 1e-6, "material left in the gap")

    def _checkClosed(self, corner, result, relief, size, kfactor):
        """The two bends of `corner` meet all around the relief: points on the seam, at every
        depth of the sheet, are in the material unless the relief is there."""
        cuts = corner._bendCuts(relief, size, 1.0, kfactor, None, None)
        least = min(leg.bendAngle for leg in corner.legs)
        inMaterial = 0
        for leg, cut in zip(corner.legs, cuts):
            axis = leg.cyl.Surface.Axis
            center = leg.cyl.Surface.Center
            center = center + axis * (corner.cornerPoint - center).dot(axis)
            radial = (corner.cornerPoint - center).normalize()
            turn = 1 if axis.cross(radial).dot(leg.towardBend) > 0 else -1
            for step in range(1, 20):
                angle = least * step / 20.0
                for depth in (0.1, 0.5, 0.9):
                    radius = leg.innerRadius + depth * corner.thk
                    along = leg.alongBend * corner._seamOffset(leg, angle, radius)
                    flat = (corner.cornerPoint + along + leg.towardBend
                            * (angle * (leg.innerRadius + kfactor * corner.thk)))
                    if cut.distToShape(Part.Vertex(flat))[0] < 0.02:
                        continue
                    turned = FreeCAD.Rotation(axis, math.degrees(angle) * turn).multVec(radial)
                    point = center + turned * radius + along
                    self.assertTrue(result.isInside(point, 1e-3, True),
                                    "open at %s" % _fmt(point))
                    inMaterial += 1
        self.assertGreater(inMaterial, 0)

    def _checkOverlappingBend(self, corner, upper, result, relief, size, keep):
        """A hat's upper bends beside the relief, with a gap: none is cut off at the miter plane
        (with an overlap that left a pocket between the overlapping bend and its wall), and
        both reach up to the gap between the rims."""
        if corner.gap <= 0:
            return
        for number, face in enumerate(_facesOnPlane(result, *upper.miterPlane()), 1):
            keep["on_miter_plane_%d" % number] = face
            self.fail("bend cut off at the miter plane")
        cuts = upper._bendCuts(relief, size, 1.0, 0.4, None, None)
        for index, leg in enumerate(upper.legs):
            end = corner._segmentEnd(index, 1, corner.gap)
            center = leg.cyl.Surface.Center
            center = center + leg.alongBend * (upper.cornerPoint - center).dot(leg.alongBend)
            radial = (upper.cornerPoint - center).normalize()
            angle = leg.bendAngle * 0.03
            along = min(corner._planeOnBend(leg, upper.cornerPoint, end, angle,
                                            upper.thk)) - 0.02
            flat = (upper.cornerPoint + leg.alongBend * along
                    + leg.towardBend * (angle * (leg.innerRadius + 0.4 * upper.thk)))
            if cuts[index].distToShape(Part.Vertex(flat))[0] < 0.02:
                continue
            point = center + leg.alongBend * along + (
                radial * math.cos(angle) + leg.towardBend * math.sin(angle)) * (
                    leg.innerRadius + 0.5 * upper.thk)
            self.assertTrue(result.isInside(point, 1e-3, True),
                            "bend cut off before the rims' gap at %s" % _fmt(point))

    def _recompute(self, obj):
        """Recompute, and if the feature failed log the exception FreeCAD swallowed."""
        obj.Document.recompute()
        log.debug("  %s: ReliefSketch=%s Miter=%s State=%s", obj.Name,
                  getattr(obj, "ReliefSketch", None), getattr(obj, "Miter", None), obj.State)
        if "Invalid" in obj.State:
            try:
                obj.Proxy.execute(obj)
            except Exception:
                log.error("%s recompute failed\n%s", obj.Name, traceback.format_exc())
        else:
            _logShape("shape", obj.Shape)


def _plate(corner_angle, thk, size=60.0):
    """Plate with a corner of `corner_angle` at the origin, its edges along the x axis and
    at that angle. 270: an L shaped plate, the notch (x < 0, y < 0) at the origin (inside
    corner)."""
    if corner_angle == 270:
        half = size / 2.0
        pts = [Vector(0, -half, 0), Vector(half, -half, 0), Vector(half, half, 0),
               Vector(-half, half, 0), Vector(-half, 0, 0), Vector(0, 0, 0)]
        return Part.Face(Part.makePolygon(pts + [pts[0]])).extrude(Vector(0, 0, thk))
    angle = math.radians(corner_angle)
    pts = [Vector(0, 0, 0), Vector(size, 0, 0),
           Vector(size + size * math.cos(angle), size * math.sin(angle), 0),
           Vector(size * math.cos(angle), size * math.sin(angle), 0)]
    return Part.Face(Part.makePolygon(pts + [pts[0]])).extrude(Vector(0, 0, thk))


def _cornerEdgeNames(shape, height):
    """Straight edges at height z that end at the corner on the z axis."""
    names = []
    for index, edge in enumerate(shape.Edges):
        if not isinstance(edge.Curve, Part.Line):
            continue
        if all(abs(vertex.Point.z - height) < 1e-6 for vertex in edge.Vertexes) and \
                any(math.hypot(vertex.Point.x, vertex.Point.y) < 1e-6 for vertex in edge.Vertexes):
            names.append("Edge%d" % (index + 1))
    return names


def _fittingSize(relief, size, shape, names, kfactor=0.4):
    """`size`, or on corners where that is too small for a Circle or Square
    (`SMCorner.checkSize`) a bit more than the smallest one."""
    corner = SMCorner(shape, *[shape.getElement(name) for name in names], allowTilted=True)
    smallest = corner.smallestSize(relief, kfactor)
    return size if size >= smallest else math.ceil(smallest * 10.5) / 10.0


def _bendEdgeNames(shape, top=True):
    """Bend edges (flat face / bend face) lying on the two corner lines, nearest first."""
    found = []
    for index, edge in enumerate(shape.Edges):
        if not isinstance(edge.Curve, Part.Line):
            continue
        faces = shape.ancestorsOfType(edge, Part.Face)
        flats = [face for face in faces if isinstance(face.Surface, Part.Plane)]
        if not flats or not any(isinstance(face.Surface, Part.Cylinder) for face in faces):
            continue
        normal = flats[0].normalAt(*flats[0].Surface.parameter(edge.CenterOfMass))
        if abs(abs(normal.z) - 1) > 1e-6 or top != (normal.z > 0):
            continue
        start = Vector(edge.Vertexes[0].Point.x, edge.Vertexes[0].Point.y, 0)
        direction = edge.Vertexes[-1].Point - edge.Vertexes[0].Point
        direction.z = 0
        if start.cross(direction).Length / direction.Length > 1e-4:
            continue
        found.append((min(math.hypot(vertex.Point.x, vertex.Point.y) for vertex in edge.Vertexes),
                      "Edge%d" % (index + 1)))
    found.sort()
    return [name for _, name in found]


# Simulate imported parts by writing them to a STEP file and reading them back (STEP
# topology). Off by default; turn on with the environment variable SM_TEST_STEP=1.
USE_STEP = os.environ.get("SM_TEST_STEP", "0") == "1"


def _stepRoundtrip(shape):
    """Simulate an imported part: no SheetMetal history (and with SM_TEST_STEP=1, STEP
    topology). Without STEP it is a plain copy of the shape."""
    if not USE_STEP:
        return shape.copy()
    handle, path = tempfile.mkstemp(suffix=".step")
    os.close(handle)
    try:
        shape.exportStep(path)
        return Part.read(path)
    finally:
        os.remove(path)


def _splitFaces(shape, xs=(), ys=(), zs=()):
    """Same solid with extra edges: sliced by planes and fused back without cleanup.

    `xs`, `ys`, `zs`: positions of the cutting planes perpendicular to the X, Y, Z axis.
    """
    import BOPTools.SplitAPI
    big = shape.BoundBox.DiagonalLength * 4
    half = -big / 2
    cutters = [Part.makePlane(big, big, Vector(xPos, half, half), Vector(1, 0, 0)) for xPos in xs]
    cutters += [Part.makePlane(big, big, Vector(half, yPos, half), Vector(0, 1, 0)) for yPos in ys]
    cutters += [Part.makePlane(big, big, Vector(half, half, zPos), Vector(0, 0, 1)) for zPos in zs]
    pieces = BOPTools.SplitAPI.slice(shape, cutters, "Split").Solids
    return pieces[0].multiFuse(pieces[1:]).Solids[0]


class TestCornerMiter(_LoggedTestCase):
    """Miter on imported (history-less) corners."""

    @classmethod
    def setUpClass(cls):
        cls.doc = FreeCAD.newDocument("CornerMiter")
        cls.cases = {}
        for key, corner_angle, angle, radius, thk in [
                ("right", 90, 90, 2.0, 1.0),
                ("small-radius", 90, 90, 1.0, 2.0),
                ("obtuse", 135, 90, 2.0, 1.0),
                ("leaning-in", 90, 135, 2.0, 1.0)]:
            try:
                cls.cases[key] = (cls._walls(corner_angle, angle, radius, thk),
                                  radius + thk)
            except Exception:
                log.error("Fixture %s failed\n%s", key, traceback.format_exc())
                raise
            _logShape("fixture " + key, cls.cases[key][0])

    @classmethod
    def tearDownClass(cls):
        FreeCAD.closeDocument(cls.doc.Name)

    @classmethod
    def _walls(cls, corner_angle, angle, radius, thk):
        import SheetMetalCmd
        plate = cls.doc.addObject("Part::Feature", "Plate")
        plate.Shape = _plate(corner_angle, thk)
        wall = cls.doc.addObject("Part::FeaturePython", "Wall")
        SheetMetalCmd.SMBendWall(wall, plate, _cornerEdgeNames(plate.Shape, thk))
        wall.length = 20.0
        wall.radius = radius
        wall.angle = angle
        cls.doc.recompute()
        return wall.Shape.copy()

    def _corner(self, shape, top=True):
        edges = [shape.getElement(edgeName) for edgeName in _bendEdgeNames(shape, top)[:2]]
        return SMCorner(shape, *edges)

    def _variants(self, base, outer):
        round_relief = base.cut(Part.makeCylinder(outer * 0.9, 200,
                                                  Vector(-outer * 0.3, -outer * 0.3, -100)))
        return {
            "round relief": round_relief,
            "rectangular relief": base.cut(Part.makeBox(outer + 1.5, outer + 1.5, 200,
                                                        Vector(-outer, -outer, -100))),
            "closed corner": base.fuse(Part.makeBox(outer + 0.5, outer + 0.5,
                                                    base.BoundBox.ZMax,
                                                    Vector(-outer - 0.5, -outer - 0.5, 0))
                                       ).removeSplitter(),
            "extra edges": _splitFaces(base, xs=(0.7, 3.3, -1.0), ys=(1.1,), zs=(1.5, 5.0)),
            "relief and extra edges": _splitFaces(round_relief, xs=(0.4, 2.0),
                                                  ys=(0.9, 4.0), zs=(3.0,)),
        }

    def test_miter(self):
        """Every corner and variant: valid, closed on the miter plane, only the corner
        replaced."""
        for key, (base, outer) in self.cases.items():
            for name, shape in self._variants(base, outer).items():
                with self.subTest(case=key, variant=name), \
                        self._artifacts("%s_%s" % (key, name)) as keep:
                    shape = _stepRoundtrip(shape)
                    keep["input"] = shape
                    corner = self._corner(shape)
                    result = self._build(corner, 0.0)
                    keep["result"] = result
                    self._checkMiter(shape, corner, result, keep)

    def test_gap(self):
        """Miter with a gap: outside corners on square, sharp and obtuse base angles,
        walls leaning in, inside corners; gaps smaller and larger than the original
        corner's (where the cut plane would reach into the original wall)."""
        import SheetMetalCmd
        cases = [(key, base, outer) for key, (base, outer) in self.cases.items()]
        cases.append(("sharp", self._walls(45, 90, 2.0, 1.0), 3.0))   # "obtuse": 135.
        points = [Vector(0, -30, 0), Vector(30, -30, 0), Vector(30, 30, 0), Vector(-30, 30, 0),
                  Vector(-30, 0, 0), Vector(0, 0, 0)]
        plate = self.doc.addObject("Part::Feature", "LPlate")
        plate.Shape = Part.Face(Part.makePolygon(points + [points[0]])).extrude(Vector(0, 0, 1))
        wall = self.doc.addObject("Part::FeaturePython", "NotchWall")
        SheetMetalCmd.SMBendWall(wall, plate, _cornerEdgeNames(plate.Shape, 1.0))
        wall.length = 10.0
        wall.radius = 2.0
        self.doc.recompute()
        cases.append(("inside", wall.Shape.copy(), 3.0))
        for key, base, outer in cases:
            for gap in (0.5, 2.0):
                for name, shape in (("clean", base),
                                    ("round relief", self._variants(base, outer)["round relief"])):
                    with self.subTest(case=key, gap=gap, variant=name), \
                            self._artifacts("gap_%s_%s_%s" % (key, gap, name)) as keep:
                        shape = _stepRoundtrip(shape)
                        keep["input"] = shape
                        corner = self._corner(shape)
                        result = self._build(corner, gap)
                        keep["result"] = result
                        self._checkMiter(shape, corner, result, keep)

    def test_overlap(self):
        """Left / Right overlap, closed and with a gap, on every corner (clean and with an
        old relief): flanges cut square, nothing in the gap."""
        for key, (base, outer) in self.cases.items():
            for name, shape in (("clean", base),
                                ("round relief", self._variants(base, outer)["round relief"])):
                shape = _stepRoundtrip(shape)
                for overlap in ("Left", "Right"):
                    for gap in (0.0, 1.0):
                        with self.subTest(case=key, variant=name, overlap=overlap, gap=gap), \
                                self._artifacts("overlap_%s_%s_%s_%s"
                                                % (key, name, overlap, gap)) as keep:
                            keep["input"] = shape
                            corner = self._corner(shape)
                            result = self._build(corner, gap, overlap)
                            keep["result"] = result
                            self._checkMiter(shape, corner, result, keep)

    def test_overlap_sides(self):
        """Left / Right as seen from outside the corner, flat face down (walls up). The
        corner is at the origin, its edges along +x and +y: seen from (-1, -1), the
        wall along x is on the right. Same from either face of the sheet; on a symmetric
        corner Left and Right are mirror images (same volume)."""
        for key in ("right", "leaning-in"):
            base, _ = self.cases[key]
            up = Vector(0, 0, 1 if base.BoundBox.ZMax > 1.5 else -1)
            view = Vector(1, 1, 0).normalize()
            xIsRight = Vector(1, 0, 0).dot(view.cross(up)) > 0
            volumes = {}
            for top in (True, False):
                for overlap in ("Left", "Right"):
                    with self.subTest(case=key, top=top, overlap=overlap):
                        corner = self._corner(base, top=top)
                        cover = corner.legs[corner.overlapIndex(overlap)]
                        alongX = abs(cover.alongBend.x) > 1 - 1e-6
                        self.assertEqual(alongX, xIsRight == (overlap == "Right"),
                                         "wrong wall overlaps")
                        volumes[top, overlap] = self._build(corner, 0.0, overlap).Volume
            log.debug("  %s volumes: %s", key, volumes)
            for top in (True, False):
                self.assertAlmostEqual(volumes[top, "Left"], volumes[top, "Right"], places=3)
            self.assertAlmostEqual(volumes[True, "Left"], volumes[False, "Left"], places=3)

    def test_gap_same_for_damaged_corners(self):
        """With a gap, damaged corners give the same result as the undamaged part."""
        base, outer = self.cases["right"]
        clean = self._build(self._corner(base), 1.0).Volume
        for name, shape in self._variants(base, outer).items():
            with self.subTest(variant=name):
                result = self._build(self._corner(_stepRoundtrip(shape)), 1.0)
                self.assertAlmostEqual(result.Volume, clean, places=3)

    def test_box(self):
        """Box: walls on all four edges of the plate. Leaning in, each wall is mitered at
        both ends, leaving only a short undamaged part in its middle."""
        import SheetMetalCmd
        for angle in (90, 135):
            with self.subTest(angle=angle), self._artifacts("box_%d" % angle) as keep:
                plate = self.doc.addObject("Part::Feature", "BoxPlate")
                plate.Shape = Part.makeBox(60, 40, 1)
                top = ["Edge%d" % (index + 1) for index, edge in enumerate(plate.Shape.Edges)
                       if all(abs(vertex.Point.z - 1) < 1e-6 for vertex in edge.Vertexes)]
                wall = self.doc.addObject("Part::FeaturePython", "BoxWall")
                SheetMetalCmd.SMBendWall(wall, plate, top)
                wall.length = 20.0
                wall.radius = 2.0
                wall.angle = angle
                self.doc.recompute()
                shape = _stepRoundtrip(wall.Shape)
                keep["input"] = shape
                corner = self._corner(shape)
                result = self._build(corner, 0.0)
                keep["result"] = result
                self._checkMiter(shape, corner, result, keep)

    def test_inside_corner(self):
        """Inside corner: walls on the two edges of a notch in an L shaped plate (like
        the user's 'inverted' part). Both walls lie in the notch and meet there."""
        import SheetMetalCmd
        thk, radius = 1.0, 2.0
        outer = radius + thk
        points = [Vector(0, -30, 0), Vector(30, -30, 0), Vector(30, 30, 0), Vector(-30, 30, 0),
                  Vector(-30, 0, 0), Vector(0, 0, 0)]
        for angle in (45, 90, 135):
            plate = self.doc.addObject("Part::Feature", "LPlate")
            plate.Shape = Part.Face(Part.makePolygon(points + [points[0]])).extrude(
                Vector(0, 0, thk))
            wall = self.doc.addObject("Part::FeaturePython", "NotchWall")
            SheetMetalCmd.SMBendWall(wall, plate, _cornerEdgeNames(plate.Shape, thk))
            wall.length = 10.0
            wall.radius = radius
            wall.angle = angle
            self.doc.recompute()
            base = wall.Shape.copy()
            relief = Part.makeCylinder(outer * 0.9, 200, Vector(-outer * 0.3, -outer * 0.3, -100))
            for variant, shape in (("clean", base), ("round relief", base.cut(relief))):
                with self.subTest(angle=angle, variant=variant), \
                        self._artifacts("inside_%d_%s" % (angle, variant)) as keep:
                    shape = _stepRoundtrip(shape)
                    keep["input"] = shape
                    corner = self._corner(shape)
                    self.assertTrue(corner.inside)
                    result = self._build(corner, 0.0)
                    keep["result"] = result
                    self._checkMiter(shape, corner, result, keep)

    # Top edge of a wall: length of the flange = first + rate * distance from the corner.
    SLOPES = {"falling": (8.0, 0.15), "rising": (15.0, -0.12), "chamfer": (6.0, 1.0)}

    @staticmethod
    def _slopeTool(corner, index, first, rate):
        """What a straight top edge (see SLOPES) cuts from the flange of leg `index`, on
        that leg's side of the seam only, also where a miter continues the flange."""
        from SheetMetalCornerReliefCmd import _halfSpace
        corner._seam()
        leg = corner.legs[index]
        size = 200.0
        along = leg.alongBend
        start = leg.tangent + along * (corner.cornerPoint - leg.tangent).dot(along)
        normal = (leg.flangeDir + along * rate).normalize()     # Out of the material.
        slab = _slab(leg.seamInner + leg.seamOut * (corner.thk / 2.0), leg.seamOut,
                     corner.thk, size)
        point, seam = corner.seamPlane()
        if index == 1:
            seam = -seam
        return slab.common(_halfSpace(start + leg.flangeDir * first, -normal, size)).common(
            _halfSpace(point, seam, size))

    def _checkSlopes(self, slopes):
        """Walls whose top edge slopes (or has a chamfer at the corner): the miter carries
        the slope on. So mitering the sloped wall gives the same as mitering the straight
        one and cutting the slope afterwards."""
        for key in ("right", "obtuse", "leaning-in"):
            base, outer = self.cases[key]
            for name, shape in (("clean", base),
                                ("round relief", self._variants(base, outer)["round relief"])):
                for slope in slopes:
                    for gap, overlap, both in ((0.0, "None", False), (1.0, "None", True),
                                               (0.5, "Left", False)):
                        with self.subTest(case=key, variant=name, slope=slope, gap=gap,
                                          both=both), self._artifacts("slope_%s_%s_%s_gap%g_%s" % (
                                              key, name, slope, gap, overlap)) as keep:
                            plain = self._corner(shape)
                            reference = self._build(plain, gap, overlap)
                            tools = [self._slopeTool(plain, index, *self.SLOPES[slope])
                                     for index in range(2 if both else 1)]
                            sloped = _stepRoundtrip(shape.cut(tools))
                            keep["input"] = sloped
                            corner = self._corner(sloped)
                            result = self._build(corner, gap, overlap)
                            keep["result"] = result
                            self._checkMiter(sloped, corner, result, keep)
                            if overlap != "None":
                                # The overlapping wall runs past the seam, where the
                                # tools end.
                                continue
                            expected = reference.cut(tools)
                            keep["expected"] = expected
                            self.assertLess(_shapeDifference(result, expected), 1e-3)

    def test_slope(self):
        """A wall whose top edge slopes at the corner: the same as mitering the straight wall
        and cutting the slope afterwards."""
        self._checkSlopes(("falling", "rising"))

    def test_chamfer(self):
        """A wall with a chamfer at the corner: the same as mitering the straight wall and
        cutting the chamfer afterwards."""
        self._checkSlopes(("chamfer",))

    def test_step(self):
        """Walls that are lower or higher next to the corner: the miter carries that height
        on, the same as mitering the straight wall and cutting the step afterwards. Also
        where the step is so short that the wall behind it has to be used, and with a
        slanted side."""
        from SheetMetalCornerReliefCmd import _halfSpace
        for key in ("right", "obtuse", "leaning-in"):
            base, outer = self.cases[key]
            for name, shape in (("clean", base),
                                ("round relief", self._variants(base, outer)["round relief"])):
                plain = self._corner(shape)
                references = {0.0: self._build(plain, 0.0),
                              1.0: self._build(self._corner(shape), 1.0)}
                leg = plain.legs[0]
                for step, lower, width, slant in (
                        ("lower", True, 16.0, 0.0), ("higher", False, 20.0, 0.0),
                        ("short", True, 4.0, 0.0), ("slanted", True, 12.0 if key == "leaning-in" else 5.0, -0.6)):
                    # Up to `width` from the corner (at the step's height), or beyond it.
                    side = (leg.flangeDir * slant - leg.alongBend).normalize()
                    tool = self._slopeTool(plain, 0, 8.0, 0.0).common(_halfSpace(
                        leg.tangent + leg.alongBend * (plain.cornerPoint - leg.tangent).dot(
                            leg.alongBend) - leg.alongBend * width + leg.flangeDir * 8.0,
                        side if lower else -side, 200.0))
                    stepped = _stepRoundtrip(shape.cut(tool))
                    for gap, reference in references.items():
                        with self.subTest(case=key, variant=name, step=step, gap=gap), \
                                self._artifacts("step_%s_%s_%s_gap%g" % (
                                    key, name, step, gap)) as keep:
                            keep["input"] = stepped
                            result = keep["result"] = self._build(self._corner(stepped), gap)
                            keep["expected"] = reference.cut(tool)
                            self.assertTrue(result.isValid())
                            self.assertEqual(len(result.Solids), 1)
                            self.assertLess(_shapeDifference(result, keep["expected"]), 1e-3)

    def test_damaged_step(self):
        """A step with an old cut in the bend below most of it: the step is still kept."""
        from SheetMetalCornerReliefCmd import _halfSpace
        base, _ = self.cases["right"]
        plain = self._corner(base)
        reference = self._build(plain, 0.5)
        leg = plain.legs[0]
        along = leg.alongBend
        start = leg.tangent + along * (plain.cornerPoint - leg.tangent).dot(along)
        tool = self._slopeTool(plain, 0, 8.0, 0.0).common(
            _halfSpace(start - along * 5.0, -along, 200.0))
        # Uneven, so that no two sections are alike; open to the end of the wall.
        damage = _slab(leg.seamInner, leg.seamOut, 3.0, 200.0).common(
            _halfSpace(start + leg.flangeDir * 2.0, leg.flangeDir + along * 0.3, 200.0)).common(
            _halfSpace(start - leg.flangeDir * 6.0, -leg.flangeDir, 200.0)).common(
            _halfSpace(start - along * 4.2, -along, 200.0)).common(
            _halfSpace(start, plain.seamPlane()[1], 200.0))
        stepped = base.cut(tool).cut(damage)
        stepped = max(stepped.Solids, key=lambda solid: solid.Volume)
        with self._artifacts("damaged_step") as keep:
            keep["input"] = stepped
            result = keep["result"] = self._build(self._corner(stepped), 0.5)
            keep["expected"] = reference.cut(tool)
            self.assertTrue(result.isValid())
            self.assertLess(_shapeDifference(result, keep["expected"]), 1e-3)

    def test_hole(self):
        """A hole next to the corner is kept (an old relief is not): mitering gives the same
        as mitering without the hole and drilling it afterwards. In the wall, and across
        the edge between bend and wall; as close to the corner as there is material all
        around it."""
        radius = 0.7
        for key in ("right", "obtuse", "leaning-in"):
            base, outer = self.cases[key]
            for name, shape in (("clean", base),
                                ("round relief", self._variants(base, outer)["round relief"])):
                plain = self._corner(shape)
                references = {0.0: self._build(plain, 0.0),
                              1.0: self._build(self._corner(shape), 1.0)}
                leg = plain.legs[0]
                along, out, thk = leg.alongBend, leg.seamOut, plain.thk
                start = leg.tangent + along * (plain.cornerPoint - leg.tangent).dot(along)

                def drill(height, distance, size):
                    middle = start + leg.flangeDir * height - along * distance
                    middle += out * (leg.seamInner - middle).dot(out)
                    return Part.makeCylinder(size, thk * 1.5, middle - out * thk * 0.25, out)

                for height in (0.0, 5.0):
                    around = [step * 0.25 for step in range(-24, 60)]
                    whole = shape.common(drill(height, leg.far / 2.0, radius + 0.1)).Volume
                    distance = next(at for at in around if all(
                        abs(part.common(drill(height, at, radius + 0.1)).Volume - whole)
                        < 1e-6 for part in (shape, references[0.0])))
                    hole = drill(height, distance, radius)
                    drilled = _stepRoundtrip(shape.cut(hole))
                    for gap, reference in references.items():
                        with self.subTest(case=key, variant=name, height=height, gap=gap), \
                                self._artifacts("hole_%s_%s_%g_gap%g" % (
                                    key, name, height, gap)) as keep:
                            keep["input"] = drilled
                            corner = self._corner(drilled)
                            result = keep["result"] = self._build(corner, gap)
                            keep["expected"] = reference.cut(hole)
                            self.assertTrue(result.isValid())
                            self.assertEqual(len(result.Solids), 1)
                            self.assertLess(_shapeDifference(result, keep["expected"]), 1e-3)

    def test_slope_relief(self):
        """Every relief type on a mitered corner with a sloping wall: valid, one solid, no
        slivers. Without a slope the same relief removes (Weld: adds) as much."""
        base, outer = self.cases["right"]
        imported = self.doc.addObject("Part::Feature", "Sloped")
        level = self.doc.addObject("Part::Feature", "Level")
        names = _bendEdgeNames(base, True)[:2]
        level.Shape = base
        for slope in ("falling", "rising"):
            corner = self._corner(base)
            imported.Shape = base.cut(self._slopeTool(corner, 0, *self.SLOPES[slope]))
            slopedNames = _bendEdgeNames(imported.Shape, True)[:2]
            for relief in ("Circle", "Square", "Weld"):
                with self.subTest(slope=slope, relief=relief), \
                        self._artifacts("slope_%s_%s" % (slope, relief)) as keep:
                    volumes = []
                    for part, edges in ((level, names), (imported, slopedNames)):
                        plain, relieved = [smCornerR(
                            reliefsketch=kind, size=3.0 if relief != "Weld" else 1.0,
                            kfactor=0.4, selEdgeNames=edges, MainObject=part, miter=True,
                            miterGap=0.5) for kind in ("None", relief)]
                        volumes.append(relieved.Volume - plain.Volume)
                    keep["input"], keep["result"] = imported.Shape, relieved
                    self.assertTrue(relieved.isValid())
                    self.assertEqual(len(relieved.Solids), 1)
                    self.assertGreater(min(face.Area for face in relieved.Faces), 1e-3)
                    self.assertAlmostEqual(volumes[0], volumes[1], places=3)

    def test_hat(self):
        """Hat base shape: each leg's profile has a second bend and a rim beyond its wall.
        The miter keeps them: the upper bends end with their walls, and the rims run on
        and meet on their own diagonal (through the point where their start lines cross),
        with the gap. Same corner with and without the base shape's filled gaps."""
        import SheetMetalBaseShapeCmd
        from SheetMetalCornerReliefCmd import _halfSpace
        thk, radius, flange = 1.0, 1.0, 10.0
        results = {}
        for fill in (True, False):
            shape = SheetMetalBaseShapeCmd.smCreateBaseShape(
                "Hat", thk, radius, 40.0, 60.0, 20.0, flange, fill, "0,0")
            shape = _stepRoundtrip(shape)
            bound = shape.BoundBox
            # The base's bend edges at the corner (x min, y max): on its top face.
            edges = []
            for edge in shape.Edges:
                faces = shape.ancestorsOfType(edge, Part.Face)
                if (isinstance(edge.Curve, Part.Line)
                        and sorted(type(face.Surface).__name__ for face in faces)
                        == ["Cylinder", "Plane"]
                        and all(abs(vertex.Point.z - thk) < 1e-6 for vertex in edge.Vertexes)):
                    edges.append((min(vertex.Point.x - vertex.Point.y
                                      for vertex in edge.Vertexes), edge))
            edges = [edge for _, edge in sorted(edges, key=lambda item: item[0])[:2]]
            # Where the rims start, and their diagonal.
            meet = Vector(bound.XMin + flange - radius, bound.YMax - flange + radius, 0)
            diagonal = Vector(1, 1, 0).normalize()
            rims = Part.makeBox(flange - radius, flange - radius, thk,
                                Vector(bound.XMin, meet.y, bound.ZMax - thk))
            for gap in (0.0, 1.0):
                with self.subTest(fill=fill, gap=gap), \
                        self._artifacts("hat_fill%d_gap%g" % (fill, gap)) as keep:
                    keep["input"] = shape
                    corner = SMCorner(shape, *edges)
                    self.assertFalse(corner.inside)
                    result = self._build(corner, gap)
                    keep["result"] = result
                    self._checkMiter(shape, corner, result, keep)
                    size = 2.0 * bound.DiagonalLength
                    # Beyond the gap on each side of the diagonal.
                    halves = [rims.common(_halfSpace(meet + normal * (gap / 2.0 + 1e-3),
                                                     -normal, size))
                              for normal in (diagonal, -diagonal)]
                    for number, half in enumerate(halves, 1):
                        missing = half.cut(result)
                        if missing.Volume > 1e-6:
                            keep["rim_%d_missing" % number] = missing
                        self.assertLess(missing.Volume, 1e-6,
                                        "rim %d not continued up to its miter" % number)
                    if gap > 0:
                        slab = _slab(meet, diagonal, gap - 2e-3, size).common(rims)
                        inGap = result.common(slab)
                        if inGap.Volume > 1e-6:
                            keep["material_in_rim_gap"] = inGap
                        self.assertLess(inGap.Volume, 1e-6, "material left in the rims' gap")
                    region = Part.makeBox(20, 20, bound.ZMax + 2,
                                          Vector(bound.XMin - 1, bound.YMax - 19, -1))
                    results[fill, gap] = result.common(region)
        for gap in (0.0, 1.0):
            with self.subTest(gap=gap, compare="fill"):
                self.assertLess(_shapeDifference(results[True, gap], results[False, gap]),
                                1e-4, "the filled gaps change the mitered corner")

    def test_hat_weld(self):
        """Weld on a hat with the miter: the base corner and the upper one are both welded, the
        same as mitering first and welding each with Miter off."""
        self._checkUpperWeld("Hat")

    def test_box_weld(self):
        """Weld on a box with the miter: the base corner and the upper one are both welded, the
        same as mitering first and welding each with Miter off."""
        self._checkUpperWeld("Box")

    def _checkUpperWeld(self, kind):
        """Weld on a mitered hat or box corner fills the upper corner as well: tabs between the
        upper bends and the rims, with a weld hole there too. The same shape as mitering
        first (relief None) and welding its two corners with Miter off. The rims' gap stays open."""
        import SheetMetalBaseShapeCmd
        thk, radius, flange = 1.0, 1.0, 7.0
        shape = SheetMetalBaseShapeCmd.smCreateBaseShape(
            kind, thk, radius, 30.0, 40.0, 12.0, flange, False, "0,0")
        bound = shape.BoundBox
        hat = self.doc.addObject("Part::Feature", "Hat")
        hat.Shape = shape
        edges = []
        for number, edge in enumerate(shape.Edges, 1):
            faces = shape.ancestorsOfType(edge, Part.Face)
            if (isinstance(edge.Curve, Part.Line)
                    and sorted(type(face.Surface).__name__ for face in faces)
                    == ["Cylinder", "Plane"]
                    and all(abs(vertex.Point.z - thk) < 1e-6 for vertex in edge.Vertexes)):
                edges.append((min(vertex.Point.x - vertex.Point.y
                                  for vertex in edge.Vertexes), "Edge%d" % number))
        names = [name for _, name in sorted(edges)[:2]]
        # Where the rims' bend lines cross, and the part of the rims at the corner.
        inset = flange - radius if kind == "Hat" else radius + thk
        meet = Vector(bound.XMin + inset, bound.YMax - inset, 0)
        width = flange - radius
        rims = Part.makeBox(width, width, thk, Vector(
            bound.XMin if kind == "Hat" else meet.x,
            meet.y if kind == "Hat" else meet.y - width, bound.ZMax - thk))
        diagonal = Vector(1, 1, 0).normalize()
        upper = Part.makeBox(60, 60, 20, Vector(-30, -30, bound.ZMax - radius - thk - 1e-3))
        for gap in (0.0, 0.1, 1.0):
            corner = SMCorner(shape, *[shape.getElement(name) for name in names])
            mitered = corner.build(gap)
            step = self.doc.addObject("Part::Feature", "HatMitered")
            step.Shape = mitered
            stepNames = ["Edge%d" % number for edge in corner.bendEdges(mitered)
                         for number, other in enumerate(step.Shape.Edges, 1)
                         if other.isSame(edge)]
            for size in (0.0, 1.6):
                with self.subTest(gap=gap, size=size), \
                        self._artifacts("%s_weld_gap%g_size%g" % (kind, gap, size)) as keep:
                    keep["mitered"] = mitered
                    result = smCornerR("Weld", size, kfactor=0.4, selEdgeNames=names,
                                       MainObject=hat, miter=True, miterGap=gap)
                    keep["result"] = result
                    self.assertTrue(result.isValid())
                    self.assertEqual(len(result.Solids), 1)
                    self.assertFalse([face for face in result.Faces if face.Area < 1e-3],
                                     "sliver faces")
                    added = result.cut(mitered).common(upper)
                    removed = mitered.cut(result).common(upper)
                    keep["added"] = added
                    self.assertGreater(added.Volume, 0.5, "upper corner not filled")
                    if size > 0:
                        self.assertGreater(removed.Volume, 1e-3, "no hole in the rims")
                    else:
                        self.assertLess(removed.Volume, 1e-4, "weld removes material")
                    if gap > 0:
                        inGap = result.common(rims).common(
                            _slab(meet, diagonal, gap - 2e-3, 200.0))
                        self.assertLess(inGap.Volume, 1e-6, "material left in the rims' gap")
                    # Miter off welds the selected corner only: the lower, then the upper.
                    lower = self.doc.addObject("Part::Feature", "HatLower")
                    lower.Shape = smCornerR("Weld", size, kfactor=0.4, selEdgeNames=stepNames,
                                            MainObject=step, miter=False)
                    self.assertLess(_shapeDifference(lower.Shape.common(upper),
                                                     mitered.common(upper)), 1e-4,
                                    "welds the upper corner without the miter")
                    upperNames = [
                        "Edge%d" % number
                        for leg in corner.otherCorner(lower.Shape).legs
                        for number, edge in enumerate(lower.Shape.Edges, 1)
                        if (edge.CenterOfMass - leg.edge.CenterOfMass).Length < 1e-6
                        and abs(edge.Length - leg.edge.Length) < 1e-6]
                    expected = smCornerR("Weld", size, kfactor=0.4, selEdgeNames=upperNames,
                                         MainObject=lower, miter=False)
                    keep["expected"] = expected
                    self.assertLess(_shapeDifference(result, expected), 1e-4,
                                    "differs from welding the mitered corner")

    def test_hat_both_corners(self):
        """Reliefs on a hat: with the miter both corners get the relief, whichever is selected;
        with Miter off only the selected one."""
        self._checkBothCorners("Hat")

    def test_box_both_corners(self):
        """Reliefs on a box: with the miter both corners get the relief, whichever is selected;
        with Miter off only the selected one."""
        self._checkBothCorners("Box")

    def _checkBothCorners(self, kind):
        """Hat or box with Miter on: every relief type goes to the lower and the upper corner, and
        selecting the upper bend edges (either side of the rims) gives the same part as the
        lower ones. Miter off: only the selected corner changes."""
        import SheetMetalBaseShapeCmd
        thk = 1.0
        shape = SheetMetalBaseShapeCmd.smCreateBaseShape(
            kind, thk, 1.0, 30.0, 40.0, 12.0, 7.0, True, "0,0")
        bound = shape.BoundBox
        hat = self.doc.addObject("Part::Feature", "Hat")
        hat.Shape = shape

        def select(height):
            edges = []
            for number, edge in enumerate(shape.Edges, 1):
                kinds = sorted(type(face.Surface).__name__
                               for face in shape.ancestorsOfType(edge, Part.Face))
                if (isinstance(edge.Curve, Part.Line) and kinds == ["Cylinder", "Plane"]
                        and all(abs(vertex.Point.z - height) < 1e-6
                                for vertex in edge.Vertexes)):
                    edges.append((min(vertex.Point.x - vertex.Point.y
                                      for vertex in edge.Vertexes), "Edge%d" % number))
            return [name for _, name in sorted(edges)[:2]]

        half = Part.makeBox(100, 100, 50, Vector(-50, -50, bound.ZMax / 2.0))
        for miter in (False, True):
            for relief, size in (("Circle", 3.0), ("Square", 3.0), ("Square-Scaled", 1.5),
                                 ("Weld", 1.6), ("None", 0.0)):
                if relief == "None" and not miter:
                    continue
                with self.subTest(miter=miter, relief=relief), \
                        self._artifacts("%s_both_%s_%s" % (kind, relief, miter)) as keep:
                    def make(height, **options):
                        return smCornerR(relief, size, ratio=1.5, kfactor=0.4,
                                         selEdgeNames=select(height), MainObject=hat,
                                         miter=miter, miterGap=0.1, **options)
                    lower = keep["lower"] = make(thk)
                    uppers = [make(height) for height in (bound.ZMax - thk, bound.ZMax)]
                    keep["upper1"], keep["upper2"] = uppers
                    for result in [lower] + uppers:
                        self.assertTrue(result.isValid())
                        self.assertEqual(len(result.Solids), 1)
                    self.assertLess(_shapeDifference(*uppers), 0.05, "depends on the side")
                    if miter:
                        for upper in uppers:
                            self.assertLess(_shapeDifference(lower, upper), 1e-4,
                                            "depends on the selected edges")
                        plain = smCornerR("None", selEdgeNames=select(thk), MainObject=hat,
                                          miter=True, miterGap=0.1)
                    else:
                        plain = shape
                    if relief == "None":
                        continue

                    def changes(result):
                        """Changed volume in the (lower, upper) half."""
                        parts = [part for change in (plain.cut(result), result.cut(plain))
                                 for part in change.Solids]
                        return (sum(part.cut(half).Volume for part in parts),
                                sum(part.common(half).Volume for part in parts))

                    low, high = changes(lower)
                    self.assertGreater(low, 0.5, "lower corner left as it was")
                    if miter:
                        self.assertGreater(high, 0.5, "upper corner left as it was")
                        continue
                    self.assertLess(high, 1e-4, "changes the corner not selected")
                    for upper in uppers:
                        low, high = changes(upper)
                        self.assertLess(low, 1e-4, "changes the corner not selected")
                        self.assertGreater(high, 0.5, "upper corner left as it was")

        # The space between the upper bends, down to the tops of the walls below the rims:
        # the circle cuts it free.
        upper = SMCorner(shape, *[shape.getElement(name) for name in select(thk)]
                         ).otherCorner(shape)
        point, leg1, leg2 = upper.cornerPoint, *upper.legs
        square = [point + leg1.towardBend * across1 + leg2.towardBend * across2
                  for across1, across2 in ((0, 0), (2.2, 0), (2.2, 2.2), (0, 2.2), (0, 0))]
        opening = Part.Face(Part.makePolygon(square)).extrude(Vector(0, 0, -2.5))

        # With an overlap or without a gap as well.
        for gap, overlap in ((0.0, "None"), (0.5, "Left"), (0.5, "Right")):
            for relief, size in (("Circle", 3.0), ("Weld", 1.6)):
                with self.subTest(gap=gap, overlap=overlap, relief=relief), \
                        self._artifacts("%s_both_%s_gap%g_%s"
                                        % (kind, relief, gap, overlap)) as keep:
                    results = []
                    for height in (thk, bound.ZMax):
                        result = smCornerR(relief, size, kfactor=0.4, selEdgeNames=select(height),
                                           MainObject=hat, miter=True, miterGap=gap,
                                           miterOverlap=overlap)
                        keep["result%d" % len(results)] = result
                        self.assertTrue(result.isValid())
                        self.assertEqual(len(result.Solids), 1)
                        self.assertFalse([face for face in result.Faces if face.Area < 1e-3],
                                         "sliver faces")
                        results.append(result)
                    if relief == "Circle":
                        left = keep["left_in_opening"] = results[0].common(opening)
                        self.assertLess(left.Volume, 1e-4, "a wall left standing in the relief")
                    self.assertLess(_shapeDifference(*results), 1e-4,
                                    "depends on the selected edges")

    def test_box_closed_around(self):
        """The bends of a box meet all around a small relief, on the base corner and the upper
        one; the gaps between the walls and between the rims stay open."""
        self._checkUpperClosed("Box", ((0.4, "None"), (0.0, "None")))

    def test_box_closed_around_overlap(self):
        """The bends of a box meet all around a small relief, with an overlap; the gaps between
        the walls and between the rims stay open."""
        self._checkUpperClosed("Box", ((0.4, "Left"), (0.4, "Right")))

    def test_hat_closed_around(self):
        """The bends of a hat's base corner meet all around a small relief; on its upper corner
        the gaps run on into the relief."""
        self._checkUpperClosed("Hat", ((0.4, "None"), (0.0, "None")))

    def test_hat_closed_around_overlap(self):
        """The bends of a hat's base corner meet all around a small relief, with an overlap; on
        its upper corner the gaps run on into the relief."""
        self._checkUpperClosed("Hat", ((0.4, "Left"), (0.4, "Right")))

    def _checkOpened(self, corner, upper, result, relief, size, keep):
        """A hat's upper corner: the gaps run on through the bends into the relief. No bend
        hangs over past the end of its wall (no face at the start of the wall looks down), no
        slivers, and between the rims' planes nothing is left before the middle of the bend."""
        for leg in upper.legs:
            wallTop = leg.tangent
            hanging = [face for face in result.Faces if isinstance(face.Surface, Part.Plane)
                       and face.normalAt(0, 0).dot(Vector(0, 0, -1)) > 1 - 1e-6
                       and abs(face.CenterOfMass.z - wallTop.z) < 1e-5]
            for number, face in enumerate(hanging, 1):
                keep["hanging_%d" % number] = face
            self.assertFalse(hanging, "bend hangs over past its wall")
        self.assertFalse([face for face in result.Faces if face.Area < 1e-3], "sliver faces")
        self._checkOverlappingBend(corner, upper, result, relief, size, keep)
        if corner.gap > 0:
            leg = upper.legs[0]
            height = (leg.innerRadius + corner.thk) * (1.0 - math.cos(leg.bendAngle / 2.0))
            top = result.BoundBox.ZMax
            point, normal = upper.miterPlane()
            slot = _slab(point, normal, corner.gap - 2e-3, 100.0).common(
                Part.makeBox(16.0, 16.0, height, Vector(
                    upper.cornerPoint.x - 8.0, upper.cornerPoint.y - 8.0, top - height)))
            left = keep["material_in_slot"] = result.common(slot)
            self.assertLess(left.Volume, 1e-6, "the rims' gap does not reach the relief")

    def _checkUpperClosed(self, kind, gaps):
        """Box or hat with Miter on and a relief smaller than the corner's opening: the bends
        of the base corner and of a box's upper corner meet at the miter plane all around the
        relief (on a hat's upper corner the gaps run on into it, `_checkOpened`), and the gaps
        between the walls and between the rims stay open. (A larger relief takes the whole
        opening, so the closing does not show. A circle slightly wider than the bend leaves a
        crumb between itself and the seam that is left out on purpose, so it is not used
        here.)"""
        import SheetMetalBaseShapeCmd
        from SheetMetalCornerReliefCmd import _halfSpace
        shape = SheetMetalBaseShapeCmd.smCreateBaseShape(
            kind, 1.0, 1.0, 30.0, 40.0, 12.0, 7.0, True, "0,0")
        top = shape.BoundBox.ZMax
        walls = Part.makeBox(200, 200, top - 4.0, Vector(-100, -100, 2.0))
        names = TestCornerProfiles._lowerNames(shape, Vector(-18, 13, 1))
        for gap, overlap in gaps:
            for relief, size in (("Circle", 1.0), ("Square", 1.2)):
                with self.subTest(gap=gap, overlap=overlap, relief=relief), \
                        self._artifacts("%s_closed_%s_gap%g_%s"
                                        % (kind, relief, gap, overlap)) as keep:
                    keep["input"] = shape
                    corner = SMCorner(shape, *[shape.getElement(name) for name in names])
                    corner.gap, corner.overlap = gap, overlap
                    upper = corner.upperCorner(shape)
                    result = keep["result"] = corner.buildRelieved(
                        gap, overlap, relief, size, 1.0, 0.4, upper=upper)
                    self.assertTrue(result.isValid())
                    result.check(True)
                    self.assertEqual(len(result.Solids), 1)
                    self._checkClosed(corner, result, relief, size, 0.4)
                    if kind == "Box":
                        self._checkClosed(upper, result, relief, size, 0.4)
                    else:
                        self._checkOpened(corner, upper, result, relief, size, keep)
                    if gap <= 0:
                        continue
                    self._checkGap(corner, result.common(walls), keep)
                    point, normal = upper.miterPlane()
                    between = _slab(point, normal, gap - 2e-3, 100.0).common(
                        Part.makeBox(16.0, 16.0, 3.0,     # Not up to the opposite rims.
                                     upper.cornerPoint - Vector(8.0, 8.0, 2.0)))
                    for leg in upper.legs:
                        between = between.common(
                            _halfSpace(upper.cornerPoint, leg.towardBend, 200.0))
                    self.assertGreater(between.Volume, 1.0)
                    left = keep["material_between_rims"] = result.common(between)
                    self.assertLess(left.Volume, 1e-6, "material left between the rims")

    def test_same_miter_for_damaged_corners(self):
        """Old reliefs, an old closed corner, extra edges: all give the same mitered
        corner as the undamaged part."""
        for key in ("right", "small-radius", "leaning-in"):
            base, outer = self.cases[key]
            clean = self._build(self._corner(base), 0.0).Volume
            for name, shape in self._variants(base, outer).items():
                with self.subTest(case=key, variant=name):
                    result = self._build(self._corner(_stepRoundtrip(shape)), 0.0)
                    self.assertAlmostEqual(result.Volume, clean, places=3)

    def test_old_weld_corner(self):
        """An imported corner with an old Weld corner relief (tabs in the bend corner)."""
        base, _ = self.cases["right"]
        part = self.doc.addObject("Part::Feature", "WeldBase")
        part.Shape = base
        self.doc.recompute()
        welded = smCornerR(reliefsketch="Weld", size=1.0, kfactor=0.4,
                           selEdgeNames=_bendEdgeNames(base, top=False)[:2],
                           MainObject=part)
        imported = self.doc.addObject("Part::Feature", "ImportedWeld")
        imported.Shape = _stepRoundtrip(welded)
        self.doc.recompute()
        shape = imported.Shape
        # The weld tabs are replaced: the same miter as on the clean part.
        mitered = self._build(self._corner(shape), 0.0)
        self.assertTrue(mitered.isValid())
        clean = self._build(self._corner(base), 0.0)
        self.assertAlmostEqual(mitered.Volume, clean.Volume, places=3)
        for gap in (0.0, 1.0):
            with self.subTest(gap=gap):
                result = smCornerR(reliefsketch="Circle", size=3.0, kfactor=0.4,
                                   selEdgeNames=_bendEdgeNames(shape)[:2],
                                   MainObject=imported, miter=True, miterGap=gap)
                self.assertTrue(result.isValid())
                self.assertEqual(len(result.Solids), 1)

    def test_both_faces_give_same_result(self):
        """The same miter whichever face of the sheet the bend edges are selected on."""
        base, _ = self.cases["right"]
        top = self._build(self._corner(base, top=True), 0.0)
        bottom = self._build(self._corner(base, top=False), 0.0)
        self.assertAlmostEqual(top.Volume, bottom.Volume, places=3)

    def test_other_bodies_untouched(self):
        """Other solids in the shape are passed through unchanged."""
        base, outer = self.cases["right"]
        other = Part.makeBox(5, 5, 5, Vector(-30, -30, 0))
        shape = _stepRoundtrip(Part.makeCompound([
            self._variants(base, outer)["round relief"], other]))
        result = self._build(self._corner(shape), 0.0)
        self.assertEqual(len(result.Solids), 2)
        self.assertTrue(any(abs(solid.Volume - other.Volume) < 1e-6 for solid in result.Solids))

    def test_rejects_bad_selection(self):
        """Edges on different faces of the sheet raise an error."""
        base, _ = self.cases["right"]
        top = base.getElement(_bendEdgeNames(base, top=True)[0])
        bottom = base.getElement(_bendEdgeNames(base, top=False)[1])
        with self.assertRaises(SheetMetalTools.SMException):
            SMCorner(base, top, bottom)

    def test_unfold(self):
        """A mitered part can be unfolded, and keeps its volume."""
        import SheetMetalUnfoldCmd
        from SheetMetalUnfoldCmd import SMUnfold
        if not SheetMetalUnfoldCmd.NewUnfolderAvailable:
            self.skipTest("New unfolder not available")
        base, _ = self.cases["right"]
        shape = self._build(self._corner(base), 0.0)
        part = self.doc.addObject("Part::Feature", "Mitered")
        part.Shape = shape
        face = max(range(len(shape.Faces)), key=lambda index: shape.Faces[index].Area
                   if isinstance(shape.Faces[index].Surface, Part.Plane) else 0)
        unfold = self.doc.addObject("Part::FeaturePython", "Unfold")
        SMUnfold(unfold, part, ["Face%d" % (face + 1)])
        unfold.MaterialSheet = "_manual"
        self._recompute(unfold)
        self.assertNotIn("Invalid", unfold.State)
        self.assertTrue(unfold.Shape.isValid())
        self.assertAlmostEqual(unfold.Shape.Volume / shape.Volume, 1.0, places=2)


class TestCornerProfiles(_LoggedTestCase):
    """Walls with a rim on a square corner, both bends other than 90 degrees: walls leaning
    out (70) or in (110), rims bent by 70 or 110 degrees inwards (a box) or outwards (a
    hat). Where the two angles do not add up, the rims slope and lie in two planes. Both
    corners (base and upper) are mitered and relieved, the same from either selection."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.doc = FreeCAD.newDocument("CornerProfiles")

    @classmethod
    def tearDownClass(cls):
        FreeCAD.closeDocument(cls.doc.Name)
        super().tearDownClass()

    @staticmethod
    def _profile(wall, rim, inward, plate=None, base=90.0, height=9.0, width=6.0):
        """Two walls (bent by `wall` degrees) with rims (by `rim`) on the edges of `plate`
        that meet at the origin; thickness and bend radii 1."""
        from SheetMetalCmd import smBend
        base, angle = math.radians(base), math.radians(wall)
        outward = [Vector(0, -1, 0), Vector(-math.sin(base), math.cos(base), 0)]

        def facing(shape, directions, above=-1.0):
            return ["Face%d" % number for number, face in enumerate(shape.Faces, 1)
                    if isinstance(face.Surface, Part.Plane)
                    and any(face.normalAt(0, 0).dot(direction) > 0.9999
                            for direction in directions)
                    and face.CenterOfMass.z > above]

        shape = plate or _plate(math.degrees(base), 1.0, 30.0)
        shape, _ = smBend(1.0, bendR=1.0, bendA=wall, extLen=height, MainObject=shape,
                          selFaceNames=facing(shape, outward), maxExtendGap=99999)
        shape, _ = smBend(1.0, bendR=1.0, bendA=rim, extLen=width, MainObject=shape,
                          selFaceNames=facing(shape, [
                              direction * math.cos(angle) + Vector(0, 0, math.sin(angle))
                              for direction in outward], 2.0),
                          flipped=not inward, maxExtendGap=99999)
        return shape

    @staticmethod
    def _lowerNames(shape, corner=Vector(0, 0, 1)):
        """The bend edges of the base corner (at `corner`), on its inside (z = 1)."""
        found = []
        for number, edge in enumerate(shape.Edges, 1):
            kinds = sorted(type(face.Surface).__name__
                           for face in shape.ancestorsOfType(edge, Part.Face))
            if (isinstance(edge.Curve, Part.Line) and kinds == ["Cylinder", "Plane"]
                    and all(abs(vertex.Point.z - 1.0) < 1e-6 for vertex in edge.Vertexes)):
                found.append((edge.distToShape(Part.Vertex(corner))[0], "Edge%d" % number))
        return [name for _, name in sorted(found)[:2]]

    @staticmethod
    def _upperNames(shape, names):
        """The bend edges of the upper corner."""
        base = SMCorner(shape, *[shape.getElement(name) for name in names])
        return ["Edge%d" % number for leg in base.otherCorner(shape).legs
                for number, edge in enumerate(shape.Edges, 1)
                if (edge.CenterOfMass - leg.edge.CenterOfMass).Length < 1e-6
                and abs(edge.Length - leg.edge.Length) < 1e-6]

    @staticmethod
    def _newEdges(before, after, point, normal):
        """Edges of `after` in the plane (point, normal) that do not lie on an edge of
        `before`."""
        def inPlane(shape):
            return [edge for edge in shape.Edges
                    if all(abs((edge.valueAt(at) - point).dot(normal)) < 1e-5
                           for at in edge.ParameterRange)]

        def middle(edge):
            return Part.Vertex(edge.valueAt(sum(edge.ParameterRange) / 2.0))

        old = Part.Compound(inPlane(before))
        return [edge for edge in inPlane(after) if old.distToShape(middle(edge))[0] > 1e-5]

    def _checkProfile(self, wall, rim, inward):
        shape = self._profile(wall, rim, inward)
        part = self.doc.addObject("Part::Feature", "Profile")
        part.Shape = shape
        lowerNames = self._lowerNames(shape)
        upperNames = self._upperNames(shape, lowerNames)
        self.assertEqual(len(upperNames), 2)
        half = Part.makeBox(200, 200, 100, Vector(-100, -100, 6.0))
        diagonal = Vector(1, -1, 0).normalize()

        def make(relief, size, names, miter, gap=0.1, overlap="None"):
            result = smCornerR(relief, size, ratio=1.5, kfactor=0.4, selEdgeNames=names,
                               MainObject=part, miter=miter, miterGap=gap, miterOverlap=overlap)
            self.assertTrue(result.isValid())
            self.assertEqual(len(result.Solids), 1)
            self.assertFalse([face for face in result.Faces if face.Area < 1e-2], "sliver faces")
            return result

        def changed(before, after):
            """Changed volume in the (lower, upper) half."""
            pieces = before.cut(after).Solids + after.cut(before).Solids
            return (sum(piece.cut(half).Volume for piece in pieces),
                    sum(piece.common(half).Volume for piece in pieces))

        for gap, overlap in ((0.1, "None"), (1.0, "None"), (0.4, "Left"), (0.4, "Right")):
            case = "gap%g_%s" % (gap, overlap)
            with self.subTest(gap=gap, overlap=overlap), self._artifacts(case) as keep:
                keep["input"] = shape
                mitered = keep["result"] = make("None", 0.0, lowerNames, True, gap, overlap)
                self.assertLess(_shapeDifference(mitered, make(
                    "None", 0.0, upperNames, True, gap, overlap)), 1e-4,
                    "depends on the selected edges")
                # The walls and rims keep their full width and height up to the miter.
                far = Part.makeBox(200, 200, 100, Vector(12.0, -100, -50)).fuse(
                    Part.makeBox(200, 200, 100, Vector(-100, 12.0, -50)))
                self.assertLess(sum(changed(shape.common(far), mitered.common(far))), 1e-4,
                                "changed far from the corner")
                corner = SMCorner(shape, *[shape.getElement(name) for name in lowerNames])
                corner.build(gap, overlap)
                leg = corner.legs[0]
                kept = max(-(point - corner.cornerPoint).dot(leg.alongBend)
                           + (point - planePoint).dot(planeNormal)
                           / leg.alongBend.dot(planeNormal)
                           for piece, planes in corner._legParts(0, gap, overlap)
                           for planePoint, planeNormal in planes
                           for point in [edge.Vertexes[k].Point for edge in piece.Edges
                                         for k in (0, -1)])
                section = corner._legSolid(0, gap, overlap).common(Part.makePlane(
                    200, 200, Vector(kept + 1e-3, -100, -100), Vector(1, 0, 0)))
                if section.Faces:
                    self.assertAlmostEqual(section.Area, leg.profile.Area, 3,
                                           "the leg is not whole up to the miter")
                if overlap == "None":
                    # Nothing in the gap above the base bends.
                    inGap = mitered.common(_slab(Vector(0, 0, 0), diagonal, gap - 2e-3, 200.0)
                                           ).common(Part.makeBox(200, 200, 100,
                                                                 Vector(-100, -100, 2.5)))
                    if inGap.Volume > 1e-6:
                        keep["material_in_gap"] = inGap
                    self.assertLess(inGap.Volume, 1e-6, "material left in the gap")

        plain = make("None", 0.0, lowerNames, True)
        for relief, size in (("Circle", 3.0), ("Square", 3.0), ("Square-Scaled", 1.5),
                             ("Weld", 0.0), ("Weld", 1.6)):
            with self.subTest(relief=relief, size=size), \
                    self._artifacts("%s_%g" % (relief, size)) as keep:
                keep["mitered"] = plain
                result = keep["result"] = make(relief, size, lowerNames, True)
                for volume in changed(plain, result):
                    self.assertGreater(volume, 0.3, "a corner left as it was")
                self.assertLess(_shapeDifference(result, make(
                    relief, size, upperNames, True)), 1e-4, "depends on the selected edges")
                # The same on both legs.
                mirrored = keep["mirrored"] = result.mirror(Vector(0, 0, 0), diagonal)
                self.assertLess(_shapeDifference(result, mirrored), 1e-3, "not symmetric")
                if relief.startswith("Square"):
                    # One outline without steps: on each leg's flat face at most one edge
                    # across and one along its bend.
                    for names in (lowerNames, upperNames):
                        corner = SMCorner(shape, *[shape.getElement(name) for name in names],
                                          allowTilted=True)
                        for leg in corner.legs:
                            edges = self._newEdges(plain, result, corner.cornerPoint, leg.normal)
                            for number, edge in enumerate(edges, 1):
                                keep["flat_edge_%d" % number] = edge
                            self.assertLessEqual(len(edges), 2 if corner.tilted else 4,
                                                 "steps in the flat face's cut")
        for names, which in ((lowerNames, 0), (upperNames, 1)):
            with self.subTest(miter=False, corner=which), \
                    self._artifacts("no_miter_%s" % ("lower", "upper")[which]) as keep:
                result = keep["result"] = make("Circle", 3.0, names, False)
                volumes = changed(shape, result)
                self.assertGreater(volumes[which], 0.3, "corner left as it was")
                self.assertLess(volumes[1 - which], 1e-4, "changes the corner not selected")

    def test_upper_relief_overlap(self):
        """With an overlap the upper corner gets its relief, too, also on a hat with walls
        leaning in, where a bend runs on past its rim."""
        for inward in (False, True):
            shape = self._profile(110.0, 70.0, inward)
            part = self.doc.addObject("Part::Feature", "Profile")
            part.Shape = shape
            names = self._lowerNames(shape)
            half = Part.makeBox(200, 200, 100, Vector(-100, -100, 6.0))
            for overlap in ("Left", "Right"):
                def make(relief, size):
                    return smCornerR(relief, size, kfactor=0.4, selEdgeNames=names,
                                     MainObject=part, miter=True, miterGap=0.4,
                                     miterOverlap=overlap)
                plain = make("None", 0.0)
                for relief, size in (("Circle", 3.0), ("Weld", 1.6)):
                    with self.subTest(inward=inward, overlap=overlap, relief=relief), \
                            self._artifacts("upper_%s_%s_%s" % (inward, overlap, relief)) as keep:
                        keep["mitered"] = plain
                        result = keep["result"] = make(relief, size)
                        self.assertTrue(result.isValid())
                        self.assertEqual(len(result.Solids), 1)
                        change = plain.cut(result) if relief == "Circle" else result.cut(plain)
                        self.assertGreater(change.common(half).Volume, 0.3,
                                           "upper corner left as it was")

    def test_hat_weld_no_steps(self):
        """Welded hats: each upper bend's edge is one straight line in the flat pattern, from
        where the rim ends to where the wall ends, also with an overlap (once a square block of
        the bend stood out past the rim, or the top of the wall stayed bare). Built with the
        miter, and welded on the mitered part with Miter off."""
        for wall, rim, gap, overlap in ((90.0, 90.0, 0.4, "None"), (90.0, 90.0, 0.4, "Left"),
                                        (90.0, 90.0, 0.1, "Right"), (110.0, 70.0, 0.4, "Left"),
                                        (110.0, 70.0, 0.4, "Right"), (70.0, 70.0, 0.4, "Left")):
            shape = self._profile(wall, rim, False)
            part = self.doc.addObject("Part::Feature", "Profile")
            part.Shape = shape
            names = self._lowerNames(shape)
            base = SMCorner(shape, *[shape.getElement(name) for name in names])
            plain = base.build(gap, overlap)
            upper = base.upperCorner(plain)
            thk = upper.thk
            built = smCornerR("Weld", 0.0, kfactor=0.4, selEdgeNames=names, MainObject=part,
                              miter=True, miterGap=gap, miterOverlap=overlap)
            closed = self.doc.addObject("Part::Feature", "Mitered")
            closed.Shape = plain
            welded = smCornerR("Weld", 0.0, kfactor=0.4, MainObject=closed, selEdgeNames=[
                "Edge%d" % number for leg in upper.legs
                for number, edge in enumerate(plain.Edges, 1)
                if (edge.CenterOfMass - leg.edge.CenterOfMass).Length < 1e-6
                and abs(edge.Length - leg.edge.Length) < 1e-6])
            for way, result in (("built", built), ("miter off", welded)):
                with self.subTest(wall=wall, rim=rim, gap=gap, overlap=overlap, way=way), \
                        self._artifacts("steps_%g_%g_%g_%s_%s" % (
                            wall, rim, gap, overlap, way.replace(" ", "_"))) as keep:
                    keep["mitered"], keep["result"] = plain, result
                    self.assertTrue(result.isValid())
                    self.assertEqual(len(result.Solids), 1)
                    for index, leg in enumerate(upper.legs):
                        other = upper.legs[1 - index]
                        upper._flange(leg)
                        upper._flange(other)
                        rimEnd = min(-(vertex.Point - upper.cornerPoint).dot(leg.alongBend)
                                     for vertex in leg.flat.Vertexes
                                     if (vertex.Point - upper.cornerPoint).cross(
                                         leg.alongBend).Length < 1e-5)
                        planePoint, planeNormal = base.endPlane(index, gap, overlap)
                        start = upper._flangeStart(leg)
                        wallEnd = ((start - planePoint).dot(planeNormal)
                                   / leg.alongBend.dot(planeNormal))
                        centre = leg.cyl.Surface.Center
                        centre = centre + leg.alongBend * (upper.cornerPoint - centre).dot(
                            leg.alongBend)
                        radial = (upper.cornerPoint - centre).normalize()
                        for step in range(1, 20):
                            angle = leg.bendAngle * step / 20.0
                            edge = rimEnd + (wallEnd - rimEnd) * step / 20.0
                            middle = centre + (radial * math.cos(angle) + leg.towardBend
                                               * math.sin(angle)) * (leg.innerRadius + thk / 2.0)
                            inside = middle - leg.alongBend * (edge + 0.03)
                            outside = middle - leg.alongBend * (edge - 0.03)
                            point, normal = upper.cutPlane(index, 0.0)
                            covering = base.overlapIndex(overlap) == index
                            if covering or (inside - point).dot(normal) < 0:
                                self.assertTrue(result.isInside(inside, 1e-5, True),
                                                "leg %d: a step at %g" % (index, step / 20.0))
                            # Past the edge there may be the other leg's bend or wall only.
                            offset = outside - other.cyl.Surface.Center
                            offset = offset - other.alongBend * offset.dot(other.alongBend)
                            if (offset.Length < other.innerRadius - 0.01
                                    or offset.Length > other.innerRadius + thk + 0.01):
                                self.assertFalse(result.isInside(outside, 1e-5, True),
                                                 "leg %d: a block at %g" % (index, step / 20.0))

    def test_sketch_one_corner(self):
        """A sketch goes to the selected corner only, the miter closes both."""
        half = Part.makeBox(200, 200, 100, Vector(-100, -100, 6.0))
        for inward in (False, True):
            shape = self._profile(90.0, 90.0, inward)
            part = self.doc.addObject("Part::Feature", "Profile")
            part.Shape = shape
            lowerNames = self._lowerNames(shape)
            for upper, names in enumerate((lowerNames, self._upperNames(shape, lowerNames))):
                with self.subTest(inward=inward, upper=upper), \
                        self._artifacts("sketch_%s_%d" % (inward, upper)) as keep:
                    corner = SMCorner(shape, *[shape.getElement(name) for name in names],
                                      allowTilted=True)
                    sketch = self.doc.addObject("Part::Feature", "Sketch")
                    sketch.Shape = Part.Wire(Part.makeCircle(2.6, corner.reliefCenter(0.4)))
                    plain, result = [smCornerR(relief, kfactor=0.4, selEdgeNames=names,
                                               MainObject=part, miter=True, miterGap=0.1,
                                               sketch=sketch) for relief in ("None", "Sketch")]
                    keep["mitered"], keep["result"] = plain, result
                    self.assertTrue(result.isValid())
                    self.assertEqual(len(result.Solids), 1)
                    removed = plain.cut(result)
                    self.assertGreater((removed.cut(half), removed.common(half))[upper].Volume,
                                       1.0, "no relief in the selected corner")
                    if upper:
                        self.assertLess(removed.cut(half).Volume, 1e-4,
                                        "changes the corner not selected")
                    else:
                        self.assertLess(removed.common(half).Volume, 1e-4,
                                        "changes the corner not selected")

    def test_box_walls_out_rims_70(self):
        """A box whose walls lean out, with rims bent 70 degrees: overlaps, gaps and every
        relief type with the miter, and Miter off on each corner."""
        self._checkProfile(70.0, 70.0, True)

    def test_box_walls_out_rims_110(self):
        """A box whose walls lean out, with rims bent 110 degrees: overlaps, gaps and every
        relief type with the miter, and Miter off on each corner."""
        self._checkProfile(70.0, 110.0, True)

    def test_box_walls_in_rims_70(self):
        """A box whose walls lean in, with rims bent 70 degrees: overlaps, gaps and every relief
        type with the miter, and Miter off on each corner."""
        self._checkProfile(110.0, 70.0, True)

    def test_box_walls_in_rims_110(self):
        """A box whose walls lean in, with rims bent 110 degrees: overlaps, gaps and every
        relief type with the miter, and Miter off on each corner."""
        self._checkProfile(110.0, 110.0, True)

    def test_hat_walls_out_rims_70(self):
        """A hat whose walls lean out, with rims bent 70 degrees: overlaps, gaps and every
        relief type with the miter, and Miter off on each corner."""
        self._checkProfile(70.0, 70.0, False)

    def test_hat_walls_out_rims_110(self):
        """A hat whose walls lean out, with rims bent 110 degrees: overlaps, gaps and every
        relief type with the miter, and Miter off on each corner."""
        self._checkProfile(70.0, 110.0, False)

    def test_hat_walls_in_rims_70(self):
        """A hat whose walls lean in, with rims bent 70 degrees: overlaps, gaps and every relief
        type with the miter, and Miter off on each corner."""
        self._checkProfile(110.0, 70.0, False)

    def test_hat_walls_in_rims_110(self):
        """A hat whose walls lean in, with rims bent 110 degrees: overlaps, gaps and every
        relief type with the miter, and Miter off on each corner."""
        self._checkProfile(110.0, 110.0, False)

    def test_hat_small_relief_walls_out(self):
        """A small relief on a hat whose walls lean out: the gaps run on into it on the upper
        corner, without notches or slivers."""
        self._checkSmallRelief(70)

    def test_hat_small_relief_walls_in(self):
        """A small relief on a hat whose walls lean in: the gaps run on into it on the upper
        corner, without notches or slivers."""
        self._checkSmallRelief(110)

    def _checkThirdBend(self, wall, rim, inward, lip, back=False):
        """The rims bent once more (by `lip`; `back`: to the side the walls are on), as in
        SMTests/debug/more_folds.FCStd: their corner is one of its own. It leaves the gap
        between the rims open, and mitering the hat or box leaves it alone."""
        from SheetMetalCmd import smBend
        shape = self._profile(wall, rim, inward, width=5.0)
        base = SMCorner(shape, *[shape.getElement(name) for name in self._lowerNames(shape)])
        for leg in base.legs:
            base._findClean(leg)
        # The rims' free edges.
        ends = []
        for index in range(2):
            leg = base.legs[index]
            _, line, normal, direction = base._upperSegments(leg)[1]
            ends += ["Face%d" % number for number, face in enumerate(shape.Faces, 1)
                     if isinstance(face.Surface, Part.Plane)
                     and face.normalAt(0, 0).dot(direction) > 0.9999
                     and abs((face.CenterOfMass - line).dot(direction) - 5.0) < 1.5
                     and abs((face.CenterOfMass - line).dot(normal)) < 1.0]
        self.assertEqual(len(ends), 2)
        flipped = inward != back
        shape, _ = smBend(1.0, bendR=1.0, bendA=lip, extLen=6.0, MainObject=shape,
                          selFaceNames=ends, flipped=not flipped, maxExtendGap=99999)
        self.assertEqual(len(shape.Solids), 1)
        base = SMCorner(shape, *[shape.getElement(name) for name in self._lowerNames(shape)])
        for leg in base.legs:
            base._findClean(leg)
        starts = [base._upperSegments(leg)[2] for leg in base.legs]
        self.assertTrue(all(len(base._upperSegments(leg)) == 4 for leg in base.legs))
        part = self.doc.addObject("Part::Feature", "ThirdBend")

        def names(shape, which):
            if which == "base":
                return self._lowerNames(shape)
            found = []
            for leg, start in zip(base.legs, starts):
                edges = [(edge.Length, "Edge%d" % number)
                         for number, edge in enumerate(shape.Edges, 1)
                         if len(edge.Vertexes) == 2 and all(
                             (vertex.Point - start[3]).cross(leg.alongBend).Length < 1e-5
                             for vertex in edge.Vertexes)]
                found.append(max(edges)[1])
            return found

        def make(shape, which, relief, size, gap, overlap="None"):
            part.Shape = shape
            result = smCornerR(relief, size, ratio=1.5, kfactor=0.4,
                               selEdgeNames=names(shape, which), MainObject=part, miter=True,
                               miterGap=gap, miterOverlap=overlap)
            self.assertTrue(result.isValid())
            result.check(True)
            self.assertEqual(len(result.Solids), 1)
            return result

        def strips(first, last):
            """Pieces `first` to `last` of the legs' sections, carried on up to the miter."""
            solids = []
            for index, leg in enumerate(base.legs):
                point, normal = base.cutPlane(index, 0.0)
                own = _slab(point - normal * 100.0, normal, 200.0, 200.0)
                solids += [piece.extrude(leg.alongBend * 60.0).common(own)
                           for piece, _ in base._legParts(index, 0.0)[first:last]]
            return Part.makeCompound(solids)

        base._seam()
        rimSpace, lipSpace = strips(3, 4), strips(4, 6)
        below = Part.makeBox(200, 200, 3.0, Vector(-3, -3, -1.0))     # Not the lips.
        rimGap = _slab(Vector(0, 0, 0), Vector(1, -1, 0), 0.05, 200.0).common(rimSpace)

        def beyond(shape):
            return shape.common(lipSpace)

        for (relief, size), (relief2, size2), gap, overlap in (
                (("Circle", 1.7), ("Circle", 2.0), 0.2, "None"),
                (("Square", 2.0), ("Weld", 1.0), 0.5, "None"),
                (("Weld", 1.0), ("Circle", 2.0), 0.3, "Left"),
                (("None", 0.0), ("None", 0.0), 0.2, "None")):
            case = "%s_%s_gap%g_%s" % (relief, relief2, gap, overlap)
            with self.subTest(case=case), self._artifacts(case) as keep:
                keep["input"] = shape
                top = keep["top"] = make(shape, "top", relief, size, 0.2)
                added = top.cut(shape)
                inGap = keep["filled"] = added.common(rimGap)
                self.assertLess(inGap.Volume, 1e-6, "the gap between the rims got closed")
                self.assertLess(_shapeDifference(shape.common(below), top.common(below)), 1e-4,
                                "the base plate under the corner was changed")
                both = keep["result"] = make(top, "base", relief2, size2, gap, overlap)
                self.assertLess(_shapeDifference(beyond(top), beyond(both)), 1e-4,
                                "the corner beyond the rims was changed")
                other = make(shape, "base", relief2, size2, gap, overlap)
                self.assertLess(_shapeDifference(beyond(shape), beyond(other)), 1e-4,
                                "the lips were changed")
                other = keep["other_order"] = make(other, "top", relief, size, 0.2)
                self.assertLess(_shapeDifference(both, other), 2e-2, "depends on the order")

    def test_third_bend_hat(self):
        """Third bend, a hat with its rims bent up once more: that corner is one of its own;
        miter and relief on one leave the other alone, in either order."""
        self._checkThirdBend(90, 90, False, 90)

    def test_third_bend_hat_down(self):
        """Third bend, a hat with its rims bent down once more: that corner is one of its own;
        miter and relief on one leave the other alone, in either order."""
        self._checkThirdBend(90, 90, False, 90, back=True)

    def test_third_bend_hat_leaning(self):
        """Third bend, a hat with leaning walls and its rims bent once more: that corner is one
        of its own; miter and relief on one leave the other alone, in either order."""
        self._checkThirdBend(70, 70, False, 60)

    def test_third_bend_hat_sloping(self):
        """Third bend, a hat with sloping rims bent once more: that corner is one of its own;
        miter and relief on one leave the other alone, in either order."""
        self._checkThirdBend(110, 90, False, 90)

    def test_third_bend_hat_sloping_out(self):
        """Third bend, a hat with walls leaning out and sloping rims bent once more: that corner
        is one of its own; miter and relief on one leave the other alone, in either order."""
        self._checkThirdBend(70, 90, False, 90)

    def test_third_bend_box_sloping(self):
        """Third bend, a box with sloping rims bent once more: that corner is one of its own;
        miter and relief on one leave the other alone, in either order."""
        self._checkThirdBend(110, 90, True, 90)

    def test_third_bend_box(self):
        """Third bend, a box with its rims bent once more: that corner is one of its own; miter
        and relief on one leave the other alone, in either order."""
        self._checkThirdBend(90, 90, True, 90)

    def test_third_bend_box_lip(self):
        """Third bend, a box with a lip on its rims: that corner is one of its own; miter and
        relief on one leave the other alone, in either order."""
        self._checkThirdBend(90, 90, True, 90, back=True)

    def _checkSmallRelief(self, wall):
        """Hats with leaning walls and a circle smaller than the opening: where the gaps run on
        into it nothing is notched (the bend is whole right beside the circle) and no sliver is
        left."""
        for rim in (70, 110):
            shape = self._profile(wall, rim, False)
            names = self._lowerNames(shape)
            for size, overlap in ((1.2, "None"), (0.9, "Left")):
                with self.subTest(wall=wall, rim=rim, size=size, overlap=overlap), \
                        self._artifacts("hat_small_%g_%g_%g_%s"
                                        % (wall, rim, size, overlap)) as keep:
                    keep["input"] = shape
                    corner = SMCorner(shape, *[shape.getElement(name) for name in names])
                    corner.gap, corner.overlap = 0.4, overlap
                    upper = corner.upperCorner(shape)
                    result = keep["result"] = corner.buildRelieved(
                        0.4, overlap, "Circle", size, 1.0, 0.4, upper=upper)
                    self.assertTrue(result.isValid())
                    result.check(True)
                    self.assertEqual(len(result.Solids), 1)
                    self.assertFalse([face for face in result.Faces if face.Area < 1e-3],
                                     "sliver faces")
                    self._checkOverlappingBend(corner, upper, result, "Circle", size, keep)
                    cuts = upper._bendCuts("Circle", size, 1.0, 0.4, None, None)
                    checked = 0
                    for index, leg in enumerate(upper.legs):
                        # The straight edge from the wall's end, tangent to the circle.
                        opening = corner._wallOpening(index, upper, cuts[index], 0.4, 0.4,
                                                      overlap)[0]
                        axis = leg.cyl.Surface.Axis
                        center = leg.cyl.Surface.Center
                        center = center + axis * (upper.cornerPoint - center).dot(axis)
                        radial = (upper.cornerPoint - center).normalize()
                        neutral = leg.innerRadius + 0.4 * upper.thk
                        middle = leg.bendAngle * neutral / 2.0
                        for part in (0.4, 0.45, 0.49):
                            angle = leg.bendAngle * part
                            along = -middle - 0.015 - math.sqrt(
                                size ** 2 - (angle * neutral - middle) ** 2)
                            flat = Part.Vertex(upper.cornerPoint + leg.alongBend * along
                                               + leg.towardBend * (angle * neutral))
                            if any(face.distToShape(flat)[0] < 1e-3 for face in opening):
                                continue
                            checked += 1
                            for depth in (0.03, 0.5, 0.97):
                                point = (center + leg.alongBend * along + (
                                    radial * math.cos(angle) + leg.towardBend * math.sin(angle))
                                    * (leg.innerRadius + depth * upper.thk))
                                self.assertTrue(result.isInside(point, 1e-3, True),
                                                "notched at %s" % _fmt(point))
                    self.assertGreaterEqual(checked, 3)     # At least one whole leg.

    def test_sloping_rims(self):
        """The free edge of one rim slopes or has a chamfer at the corner: the miter carries
        it on, so the result is that of mitering the straight rim and cutting the slope."""
        from SheetMetalCornerReliefCmd import _halfSpace
        part = self.doc.addObject("Part::Feature", "SlopingRim")
        for wall, rim, inward in ((90, 90, False), (90, 90, True), (110, 90, False)):
            shape = self._profile(wall, rim, inward)
            plain = SMCorner(shape, *[shape.getElement(name)
                                      for name in self._lowerNames(shape)])
            reference = plain.build(0.5)
            leg = plain.legs[0]
            middle = leg.far / 2.0
            edge, direction, length = plain._freeEnd(leg, plain._section(leg, middle), middle)
            start = edge.CenterOfMass - direction * length + leg.alongBend * middle
            # This leg's side of the diagonal.
            side = Vector(1, -1, 0).normalize()
            if side.dot(leg.alongBend) < 0:
                side = -side
            rimSlab = _slab(start, plain._upperSegments(leg)[-1][2], plain.thk * 1.5,
                            200.0).common(_halfSpace(Vector(0, 0, 0), side, 200.0))
            for slope, cut, rate in (("falling", 3.5, 0.1), ("rising", 1.0, -0.08),
                                     ("chamfer", 3.5, 0.5)):
                with self.subTest(wall=wall, inward=inward, slope=slope), self._artifacts(
                        "rim_%s_%s_%s" % (wall, "box" if inward else "hat", slope)) as keep:
                    normal = (direction + leg.alongBend * rate).normalize()
                    tool = rimSlab.common(_halfSpace(
                        start + direction * (length - cut), -normal, 200.0))
                    sloped = shape.cut(tool)
                    sloped = max(sloped.Solids, key=lambda solid: solid.Volume)
                    keep["input"] = part.Shape = sloped
                    names = self._lowerNames(sloped)
                    result = SMCorner(sloped, *[sloped.getElement(name)
                                                for name in names]).build(0.5)
                    keep["result"], keep["expected"] = result, reference.cut(tool)
                    self.assertTrue(result.isValid())
                    self.assertEqual(len(result.Solids), 1)
                    self.assertLess(_shapeDifference(result, keep["expected"]), 1e-3)
                    for relief, size in (("Circle", 2.0), ("Weld", 1.0)):
                        relieved = smCornerR(relief, size, kfactor=0.4, selEdgeNames=names,
                                             MainObject=part, miter=True, miterGap=0.3)
                        self.assertTrue(relieved.isValid())
                        self.assertEqual(len(relieved.Solids), 1)
                        self.assertFalse([face for face in relieved.Faces if face.Area < 1e-2],
                                         "sliver faces")

    def test_uneven_rims(self):
        """A box whose rims have different widths: the wide rim is cut back for the gap over
        its whole width, also beyond the narrow one."""
        from SheetMetalCornerReliefCmd import _halfSpace
        shape = self._profile(90, 90, True)
        half = _halfSpace(Vector(0, 0, 0), Vector(-1, 1, 0), 200.0)
        reference = SMCorner(shape, *[shape.getElement(name)
                                      for name in self._lowerNames(shape)]).build(0.5)
        for width in (3.0, 4.5):
            with self.subTest(width=width), self._artifacts("uneven_%g" % width) as keep:
                tool = Part.makeBox(100, 100, 3, Vector(-20, width, 11.5)).common(half)
                uneven = keep["input"] = shape.cut(tool)
                result = keep["result"] = SMCorner(uneven, *[
                    uneven.getElement(name) for name in self._lowerNames(uneven)]).build(0.5)
                self.assertTrue(result.isValid())
                self.assertEqual(len(result.Solids), 1)
                self.assertLess(_shapeDifference(result, reference.cut(tool)), 1e-3)

    def test_narrow_strip(self):
        """A box corner of a narrow strip on an obtuse base (the user's special_box): the
        flat face is repaired at the corner, but nothing is filled beyond the strip's inner
        edge or in a hole in the sheet."""
        base, strip = 142.0, 7.0
        angle = math.radians(base)
        ends = [Vector(1, 0, 0), Vector(math.cos(angle), math.sin(angle), 0)]
        inner = (ends[0] + ends[1]) * (strip / math.sin(angle))
        points = [Vector(0, 0, 0), ends[0] * 30, ends[0] * 30 + Vector(0, strip, 0), inner,
                  ends[1] * 30 + Vector(math.sin(angle), -math.cos(angle), 0) * strip,
                  ends[1] * 30]
        plate = Part.Face(Part.makePolygon(points + points[:1])).extrude(Vector(0, 0, 1))
        clean = self._profile(90.0, 90.0, True, plate, base, 6.0, 4.0)
        toInside = inner * (1.0 / inner.Length)
        variants = {
            "clean": (clean, plate),
            # An old relief at the corner, wide enough to move the clean sections back.
            "relief": (clean.cut(Part.makeCylinder(4.0, 3.0, Vector(0, 0, -1))), plate),
        }
        hole = Part.makeCylinder(0.8, 3.0, toInside * 5.8 - Vector(0, 0, 1))
        variants["hole"] = (variants["relief"][0].cut(hole), plate.cut(hole))
        for name, (shape, sheet) in variants.items():
            part = self.doc.addObject("Part::Feature", "Strip")
            part.Shape = shape
            names = self._lowerNames(shape)
            for relief, size in (("None", 0.0), ("Weld", 1.6), ("Circle", 2.0)):
                with self.subTest(variant=name, relief=relief), \
                        self._artifacts("strip_%s_%s" % (name, relief)) as keep:
                    keep["input"] = shape
                    result = keep["result"] = smCornerR(
                        relief, size, kfactor=0.4, selEdgeNames=names, MainObject=part,
                        miter=True, miterGap=0.1)
                    self.assertTrue(result.isValid())
                    self.assertEqual(len(result.Solids), 1)
                    # The flat face: the wedge between the bend lines.
                    wedge = Part.Face(Part.makePolygon([
                        Vector(0, 0, 0), ends[0] * 25, (ends[0] + ends[1]) * 25, ends[1] * 25,
                        Vector(0, 0, 0)])).extrude(Vector(0, 0, 1))
                    flat = result.common(wedge)
                    self.assertLess(flat.cut(sheet).Volume, 1e-4, "filled beyond the sheet")
                    if relief == "None":
                        self.assertLess(sheet.common(wedge).cut(flat).Volume, 1e-4,
                                        "the flat face is not repaired")


class TestCornerReliefFeature(_LoggedTestCase):

    def setUp(self):
        self.doc = FreeCAD.newDocument("CornerReliefFeature")
        base = TestCornerMiter._walls.__func__(self, 90, 90, 2.0, 1.0)
        relief = Part.makeCylinder(2.7, 200, Vector(-0.9, -0.9, -100))
        self.imported = self.doc.addObject("Part::Feature", "Imported")
        self.imported.Shape = _stepRoundtrip(base.cut(relief))
        self.doc.recompute()
        self.edges = _bendEdgeNames(self.imported.Shape)[:2]

    def tearDown(self):
        FreeCAD.closeDocument(self.doc.Name)

    def _feature(self):
        obj = self.doc.addObject("Part::FeaturePython", "CornerRelief")
        SMCornerRelief(obj, self.imported, self.edges)
        return obj

    def test_new_feature(self):
        """New features cut only the relief; the miter is off and the draft's Replace
        corner / overlap properties do not exist."""
        obj = self._feature()
        self.assertFalse(obj.Miter)
        for name in ("ReplaceCorner", "OverlapSide", "OverlapRatio"):
            self.assertFalse(hasattr(obj, name), name)
        self.assertNotIn("Miter", obj.getEnumerationsOfProperty("ReliefSketch"))
        obj.ReliefSketch = "Circle"
        obj.Size = 3.0
        self._recompute(obj)
        self.assertNotIn("Invalid", obj.State)
        self.assertTrue(obj.Shape.isValid())
        self.assertEqual(len(obj.Shape.Solids), 1)

    def test_size_too_small(self):
        """Circle and Square smaller than with ratio 1 raise an error that names the smallest
        size; that size works and is the same as ratio 1. Weld takes any size."""
        def make(relief, size, miter, part=self.imported, names=self.edges):
            return smCornerR(relief, size, 1.0, kfactor=0.4, selEdgeNames=names,
                             MainObject=part, miter=miter, miterGap=0.1)

        # Two square corners' halves of the bends' developed length.
        smallest = math.pi / 2.0 * (2.0 + 0.4) / math.sqrt(2.0)
        for relief in ("Circle", "Square"):
            for miter in (True, False):
                with self.subTest(relief=relief, miter=miter):
                    for size in (0.0, 1.0, smallest - 0.001):
                        with self.assertRaisesRegex(SheetMetalTools.SMException, "too small"):
                            make(relief, size, miter)
                    try:
                        make(relief, 1.0, miter)
                    except SheetMetalTools.SMException as error:
                        named = float(re.search(r"at least ([0-9.]+) mm", str(error)).group(1))
                    self.assertAlmostEqual(named, smallest, delta=0.0011)
                    self.assertTrue(make(relief, named, miter).isValid())
                    self.assertLess(_shapeDifference(
                        make(relief, smallest, miter),
                        make(relief + "-Scaled", 0.0, miter)), 1e-3)
        self.assertTrue(make("Weld", 0.2, True).isValid())
        # The feature shows the error.
        obj = self._feature()
        obj.ReliefSketch = "Circle"
        obj.Size = 1.0
        self.doc.recompute()
        self.assertIn("Invalid", obj.State)
        # A hat whose upper bends are longer: with the miter the relief goes to both corners.
        hat = self.doc.addObject("Part::Feature", "Hat")
        hat.Shape = TestCornerProfiles._profile(70, 110, False)
        names = TestCornerProfiles._lowerNames(hat.Shape)
        lower = SMCorner(hat.Shape, *[hat.Shape.getElement(name) for name in names])
        upper = lower.otherCorner(hat.Shape)
        sizes = [corner.smallestSize("Circle", 0.4) for corner in (lower, upper)]
        self.assertLess(sizes[0] + 0.1, sizes[1])
        between = sum(sizes) / 2.0
        with self.assertRaisesRegex(SheetMetalTools.SMException, "too small"):
            make("Circle", between, True, hat, names)
        self.assertTrue(make("Circle", between, False, hat, names).isValid())

    def test_single_bend(self):
        """The end of a single bend (L profile): a bend edge and the side edge of the flat
        face, in any order and on either face. The volumes are those the original relief
        code removed (on the top face its circles removed 0.04 to 0.05 mm3 more than on the
        bottom one). Weld and miter need two bends (Weld never worked here)."""
        import SheetMetalCmd
        plate = self.doc.addObject("Part::Feature", "SinglePlate")
        plate.Shape = Part.makeBox(30, 20, 1)

        def named(shape, onEdge):
            return ["Edge%d" % number for number, edge in enumerate(shape.Edges, 1)
                    if all(onEdge(vertex.Point) for vertex in edge.Vertexes)]

        wall = self.doc.addObject("Part::FeaturePython", "SingleWall")
        SheetMetalCmd.SMBendWall(wall, plate, named(
            plate.Shape, lambda point: abs(point.y) < 1e-6 and abs(point.z - 1) < 1e-6))
        wall.length = 10
        wall.radius = 2
        self.doc.recompute()
        shape = wall.Shape
        for top in (True, False):
            height = 1.0 if top else 0.0
            bend, side = [named(shape, lambda point: abs(point.z - height) < 1e-6
                                and abs(point[axis]) < 1e-6)[0] for axis in (1, 0)]
            for relief, size, ratio, expected in (
                    ("Circle", 3.0, 1.0, 3.7654),
                    ("Square", 3.0, 1.0, 1.0399),
                    ("Circle-Scaled", 0.0, 1.5, 10.9272),
                    ("Square-Scaled", 0.0, 1.5, 5.4776)):
                for names in ([bend, side], [side, bend]):
                    with self.subTest(top=top, relief=relief, names=names), \
                            self._artifacts("single_%s_%s" % (top, relief)) as keep:
                        result = smCornerR(relief, size, ratio, kfactor=0.4,
                                           selEdgeNames=names, MainObject=wall)
                        keep["result"] = result
                        self.assertTrue(result.isValid())
                        self.assertEqual(len(result.Solids), 1)
                        self.assertLess(result.cut(shape).Volume, 1e-4, "adds material")
                        self.assertAlmostEqual(shape.cut(result).Volume, expected,
                                               delta=0.01 * expected)
            for relief, miter in (("Weld", False), ("Weld-Scaled", False), ("Circle", True)):
                with self.subTest(top=top, relief=relief, miter=miter), \
                        self.assertRaisesRegex(SheetMetalTools.SMException, "two bends"):
                    smCornerR(relief, 1.0, 1.0, kfactor=0.4, selEdgeNames=[bend, side],
                              MainObject=wall, miter=miter)

    def _weldBothSides(self, shape, size, reference=None, **options):
        """Weld `shape` with the edges on the outside and on the inside of the part selected:
        the same sound solid, and that of `reference`."""
        results = []
        for top in (False, True):
            part = self.doc.addObject("Part::Feature", "WeldPart")
            part.Shape = shape
            result = smCornerR(reliefsketch="Weld", size=size, kfactor=0.4,
                               selEdgeNames=_bendEdgeNames(shape, top=top)[:2],
                               MainObject=part, **options)
            result.check(True)
            self.assertTrue(result.isValid())
            self.assertEqual(len(result.Solids), 1)
            results.append(result)
        self.assertAlmostEqual(results[0].Volume, results[1].Volume, places=3)
        if reference is not None:
            self.assertAlmostEqual(results[0].Volume, reference.Volume, places=3)
            self.assertLess(_shapeDifference(results[0], reference), 1e-2)
        return results[0]

    def test_weld_again(self):
        """Weld again, 90 degree bends, Miter off: the same as on a clean corner. Also where the
        bends stop short of the corner."""
        self._checkWeldAgain(90, 90)

    def test_weld_again_sharp(self):
        """Weld again, 160 degree bends, Miter off: the same as on a clean corner. Also where the
        bends stop short of the corner."""
        self._checkWeldAgain(130, 160)

    def _checkWeldAgain(self, base, bend):
        """Miter off: Weld on a corner whose bends do not end at the corner point, as an older
        weld hole was cut from them (its tabs are replaced), or they stop a little short of it
        (perforated bends): the same as the weld on the whole corner."""
        clean = TestCornerMiter._walls.__func__(self, base, bend, 1.0, 1.0)
        corner = SMCorner(clean, *[clean.getElement(name)
                                   for name in _bendEdgeNames(clean, top=False)[:2]])
        short = clean
        for leg in corner.legs:
            corner._flange(leg)
            developed = corner.developedLength(leg, 0.4)
            short = short.cut(corner._bendTool(
                leg, corner._legRect(leg, 0.0, 0.1, 0.0, developed), 0.4))
        old = self._weldBothSides(clean, 0.2)
        for size in (0.0, 1.0, 2.0):
            reference = self._weldBothSides(clean, size)
            for name, shape in (("welded", old), ("short", short)):
                with self.subTest(base=base, bend=bend, size=size, part=name), \
                        self._artifacts("weld_again_%s_%d_%g" % (name, base, size)) as keep:
                    keep["input"] = shape
                    keep["result"] = self._weldBothSides(shape, size, reference)

    def test_miter_crossing_tabs(self):
        """The miter cleans up old weld tabs that run through the other bend: the same as on
        a clean corner."""
        clean = TestCornerMiter._walls.__func__(self, 130, 160, 1.0, 1.0)
        names = _bendEdgeNames(clean, top=False)[:2]
        corner = SMCorner(clean, *[clean.getElement(name) for name in names])
        # Each bend with a tab through the other bend, and a pocket where they cross: what a
        # weld of an older version left.
        tabs = []
        for leg in corner.legs:
            corner._flange(leg)
            width = corner.developedLength(leg, 0.4)
            tabs.append(corner._bendTool(leg, corner._legRect(
                leg, -2.5, 0.0, width * 0.45, width * 0.6), 0.4, margin=0.0))
        pockets = [clean.common(tab) for tab in tabs]
        self.assertGreater(min(pocket.Volume for pocket in pockets), 0.01)
        crossing = clean.fuse(tabs).cut(pockets)
        self.assertEqual(len(crossing.Solids), 1)
        for relief, size, gap, overlap in (("None", 0.0, 0.0, "None"), ("Weld", 1.0, 0.0, "None"),
                                           ("Weld", 1.0, 0.2, "None"), ("Weld", 0.2, 0.0, "Left"),
                                           ("Square-Scaled", 0.0, 0.2, "Right")):
            with self.subTest(relief=relief, size=size, gap=gap, overlap=overlap), \
                    self._artifacts("crossing_tabs_%s_%g_gap%g_%s" % (
                        relief, size, gap, overlap)) as keep:
                keep["input"] = crossing
                results = []
                for shape in (clean, crossing):
                    part = self.doc.addObject("Part::Feature", "TabPart")
                    part.Shape = shape
                    results.append(smCornerR(
                        reliefsketch=relief, size=size, ratio=1.0, kfactor=0.4,
                        selEdgeNames=_bendEdgeNames(shape, top=False)[:2], MainObject=part,
                        miter=True, miterGap=gap, miterOverlap=overlap))
                keep["expected"], keep["result"] = results
                results[1].check(True)
                self.assertEqual(len(results[1].Solids), 1)
                self.assertAlmostEqual(results[0].Volume, results[1].Volume, places=3)
                self.assertLess(_shapeDifference(*results), 1e-2)

    def test_weld_one_wall(self):
        """Only one wall runs past the corner: that one gets a tab, the hole is cut from both
        bends (the other one kept a tooth standing in it)."""
        clean = TestCornerMiter._walls.__func__(self, 90, 90, 1.0, 1.0)
        corner = SMCorner(clean, *[clean.getElement(name)
                                   for name in _bendEdgeNames(clean, top=False)[:2]])
        corner._flange(corner.legs[0])
        leg = corner.legs[0]
        # The first wall ends with its bend.
        developed = corner.developedLength(leg, 0.4)
        shape = clean.cut(corner._flangeTool(
            leg, corner._legRect(leg, -5.0, 0.0, developed, developed + 100.0), developed))
        self.assertLess(shape.Volume, clean.Volume - 0.1)
        for size in (1.0, 2.0):
            with self.subTest(size=size), \
                    self._artifacts("weld_one_wall_%g" % size) as keep:
                keep["input"] = shape
                result = self._weldBothSides(shape, size)
                keep["result"] = result
                welded = SMCorner(shape, *[shape.getElement(name) for name
                                           in _bendEdgeNames(shape, top=False)[:2]])
                welded._findHoleOnly(size / 2.0)
                self.assertEqual(sorted(welded.holeOnly), [False, True])
                for index, own in enumerate(welded.legs):
                    hole = welded.weldHole(index, size / 2.0, 0.4)
                    onBend = hole.common(welded._legRect(
                        own, 0.0, 5.0, 0.0, welded.developedLength(own, 0.4)))
                    tool = welded._bendTool(own, onBend.Faces[0], 0.4)
                    self.assertGreater(tool.common(shape).Volume, 0.05)
                    self.assertLess(tool.common(result).Volume, 1e-3, "tooth in the hole")

    def test_overlap_touching(self):
        """Overlap without a gap on nearly closed walls (160 degrees), which touch along a line
        only: merging the faces must not make the shape intersect itself."""
        clean = TestCornerMiter._walls.__func__(self, 129.2, 160, 1.0, 1.0)
        names = _bendEdgeNames(clean, top=False)[:2]
        for overlap in ("Left", "Right"):
            for relief, size in (("None", 0.0), ("Circle", 4.0), ("Weld", 1.0)):
                with self.subTest(overlap=overlap, relief=relief):
                    part = self.doc.addObject("Part::Feature", "Touching")
                    part.Shape = clean
                    result = smCornerR(reliefsketch=relief, size=size, kfactor=0.4,
                                       selEdgeNames=names, MainObject=part, miter=True,
                                       miterGap=0.0, miterOverlap=overlap)
                    result.check(True)
                    self.assertEqual(len(result.Solids), 1)

    def test_tub_weld(self):
        """Weld on the corners of the Tub base shape: the hole is one outline on each leg and
        cuts both bends alike. It was left in three pieces on one leg; at some sizes (3, 4)
        the boolean with one of them failed silently and left a tooth at the bend's end. The
        second pass cuts the hole in such pieces: `_cutChecked` has to notice the failure."""
        from SheetMetalBaseShapeCmd import smCreateBaseShape
        shape = smCreateBaseShape("Tub", 1.0, 1.0, 20.0, 30.0, 10.0, 5.0, True, "0,0")
        sheet = min((face for face in shape.Faces if isinstance(face.Surface, Part.Plane)
                     and abs(face.normalAt(0, 0).z) > 0.999), key=lambda face: face.CenterOfMass.z)
        bends = [edge for edge in sheet.Edges if edge.Length > 10]
        self.assertEqual(len(bends), 4)
        perBend = {1.0: 0.2695, 3.0: 1.8655, 4.0: 3.1978}   # Removed from each bend.
        for edge1, edge2 in itertools.combinations(bends, 2):
            ends = [[vertex.Point for vertex in edge.Vertexes] for edge in (edge1, edge2)]
            if not any(one.isEqual(two, 1e-6) for one in ends[0] for two in ends[1]):
                continue        # Opposite sides.
            for size, pieces in ((1.0, False), (3.0, False), (4.0, False),
                                 (3.0, True), (4.0, True)):
                corner = SMCorner(shape, edge1, edge2)
                point = corner.cornerPoint
                with self.subTest(point=tuple(point), size=size, pieces=pieces), \
                        self._artifacts("tub_weld_%g_%g_%g" % (point.x, point.y, size)) as keep:
                    keep["input"] = shape
                    for index in range(2):
                        self.assertEqual(len(corner.weldHole(index, size / 2, 0.48).Faces), 1)
                    if pieces:
                        whole = corner.weldHole

                        def split(index, radius, kfactor):
                            hole = whole(index, radius, kfactor)
                            circle = Part.Face(Part.Wire(Part.makeCircle(
                                radius, point, corner.faceNormal)))
                            return Part.makeCompound([circle, hole.cut(circle)])
                        corner.weldHole = split
                    result = corner.cutRelief(corner.shape, "Weld", size, 1.0, 0.48)
                    keep["result"] = result
                    self.assertTrue(result.isValid())
                    self.assertEqual(len(result.Solids), 1)
                    # A quarter of the circle in the flat face and the same from both bends.
                    # Volumes only: booleans to measure what was cut fail here as well.
                    self.assertAlmostEqual(shape.Volume - result.Volume,
                                           math.pi * size ** 2 / 16 + 2 * perBend[size],
                                           delta=1e-3)
                    for tool in corner.reliefTools("Weld", size, 1.0, 0.48):
                        self.assertFalse(corner._leftFaces(result, tool, 6),
                                         "a stray face is left in the hole")

    def test_last_relief_type(self):
        """The last relief type is remembered for new features, except Sketch (no sketch
        yet); None only with the miter. Circle-Scaled at first."""
        from SheetMetalCornerReliefCmd import lastReliefType, saveReliefType
        params, name = SheetMetalTools.params, "defaultCornerReliefType"
        saved = params.GetString(name, "")      # The user's own setting.
        try:
            params.RemString(name)
            self.assertEqual(lastReliefType(False), "Circle-Scaled")
            saveReliefType("Square")
            self.assertEqual(lastReliefType(False), "Square")
            saveReliefType("Sketch")
            self.assertEqual(lastReliefType(False), "Square")
            saveReliefType("None")
            self.assertEqual(lastReliefType(True), "None")
            self.assertEqual(lastReliefType(False), "Circle-Scaled")
        finally:
            params.RemString(name)
            if saved:
                params.SetString(name, saved)

    def test_miter_then_relief(self):
        """Miter first, then the relief type is cut into the mitered corner. The
        corner is symmetric, so the relief removes the same on both sides of the miter
        plane, and it reaches into the bends (not only the flat face)."""
        from SheetMetalCornerReliefCmd import _halfSpace
        shape = self.imported.Shape
        edges = [shape.getElement(name) for name in self.edges]
        for gap in (0.0, 1.0):
            corner = SMCorner(shape, *edges)
            mitered = corner.build(gap)
            planePoint, planeNormal = corner.miterPlane()
            size = mitered.BoundBox.DiagonalLength * 2
            flat = corner.flatSheet(size)
            # Weld (adds material) is checked in TestReliefMiter.
            for relief, size in (("Circle", 3.0), ("Square", 3.0), ("Circle-Scaled", 1.2)):
                with self.subTest(gap=gap, relief=relief), \
                        self._artifacts("miter_relief_%s_%s" % (gap, relief)) as keep:
                    obj = self._feature()
                    obj.Miter = True
                    obj.MiterGap = gap
                    obj.ReliefSketch = relief
                    obj.Size = size
                    self._recompute(obj)
                    keep["mitered"] = mitered
                    keep["result"] = obj.Shape
                    self.assertNotIn("Invalid", obj.State)
                    self.assertTrue(obj.Shape.isValid())
                    self.assertEqual(len(obj.Shape.Solids), 1)
                    removed = mitered.cut(obj.Shape)
                    keep["removed"] = removed
                    sides = [removed.common(_halfSpace(planePoint, normal, size)).Volume
                             for normal in (planeNormal, -planeNormal)]
                    inBends = removed.cut(flat).Volume
                    log.debug("  removed %s per side, %.6f in the bends", sides, inBends)
                    self.assertGreater(min(sides), 1e-3, "nothing removed")
                    self.assertAlmostEqual(sides[0], sides[1], delta=max(sides) * 1e-3,
                                           msg="relief not symmetric")
                    self.assertGreater(inBends, 1e-3, "relief does not reach the bends")

    def test_miter_gap(self):
        """Miter Gap: a larger gap leaves less material; 0 closes the corner."""
        volumes = []
        for gap in (0.0, 0.5, 1.0):
            obj = self._feature()
            obj.Miter = True
            obj.MiterGap = gap
            self._recompute(obj)
            self.assertNotIn("Invalid", obj.State)
            self.assertTrue(obj.Shape.isValid())
            self.assertEqual(len(obj.Shape.Solids), 1)
            volumes.append(obj.Shape.Volume)
        log.debug("  mitered volumes for gaps 0, 0.5, 1: %s", volumes)
        self.assertGreater(volumes[0], volumes[1])
        self.assertGreater(volumes[1], volumes[2])

    def test_miter_overlap(self):
        """Miter Overlap: None (open corner) by default; Left and Right give valid parts,
        mirror images on this symmetric corner, with more material than the open one."""
        volumes = {}
        for overlap in ("None", "Left", "Right"):
            obj = self._feature()
            self.assertEqual(obj.MiterOverlap, "None")
            obj.Miter = True
            obj.MiterOverlap = overlap
            self._recompute(obj)
            self.assertNotIn("Invalid", obj.State)
            self.assertTrue(obj.Shape.isValid())
            self.assertEqual(len(obj.Shape.Solids), 1)
            volumes[overlap] = obj.Shape.Volume
        log.debug("  volumes: %s", volumes)
        self.assertAlmostEqual(volumes["Left"], volumes["Right"], places=3)
        self.assertGreater(volumes["Left"], volumes["None"] + 1e-3)

    def test_miter_gap_only_with_miter(self):
        """Miter Gap is a miter setting: without miter it changes nothing."""
        volumes = []
        for gap in (0.0, 0.2, 0.5):
            obj = self._feature()
            obj.ReliefSketch = "Circle"
            obj.Size = 3.0
            obj.MiterGap = gap
            self._recompute(obj)
            self.assertNotIn("Invalid", obj.State)
            volumes.append(obj.Shape.Volume)
        log.debug("  volumes for gaps 0, 0.2, 0.5: %s", volumes)
        self.assertAlmostEqual(volumes[0], volumes[1], places=6)
        self.assertAlmostEqual(volumes[0], volumes[2], places=6)

    def test_old_feature_keeps_behaviour(self):
        """Features from older files get Miter off and keep their relief type."""
        obj = self._feature()
        for prop in ("MiterGap", "Miter"):
            obj.removeProperty(prop)
        obj.ReliefSketch = ["Circle", "Circle-Scaled", "Square", "Square-Scaled",
                            "Weld", "Weld-Scaled"]
        obj.ReliefSketch = "Square-Scaled"
        obj.Proxy.addVerifyProperties(obj)
        self.assertFalse(obj.Miter)
        self.assertEqual(obj.ReliefSketch, "Square-Scaled")
        self.assertIn("Sketch", obj.getEnumerationsOfProperty("ReliefSketch"))

    def test_old_file_recomputes(self):
        """A file saved by an older version: features with only the original
        properties (no Miter, MiterGap, MiterOverlap) and older relief type lists, opened
        and recomputed. Each keeps its relief type, gets the new properties (Miter off)
        and recomputes without error; a second recompute changes nothing. Weld is on an open
        corner, which it fills. The relief
        sketch of an old feature may lie beside the face (here at the sketch's default
        placement, on the other side of the sheet): it is moved onto it."""
        import SheetMetalCornerReliefCmd
        lists = {
            "no weld": ["Circle", "Circle-Scaled", "Square", "Square-Scaled", "Sketch"],
            "weld": ["Circle", "Circle-Scaled", "Square", "Square-Scaled", "Weld",
                     "Weld-Scaled", "Sketch"],
        }
        cases = [("no weld", "Square-Scaled"), ("no weld", "Circle"), ("weld", "Weld"),
                 ("weld", "Weld-Scaled"), ("weld", "Square"), ("weld", "Sketch")]
        sketch = self.doc.addObject("Sketcher::SketchObject", "ReliefSketch")
        # Larger than the part's old round relief, so it has something to cut.
        sketch.addGeometry(Part.Circle(Vector(-1, -1, 0), Vector(0, 0, 1), 4.0))
        # The other corner is closed: Weld needs a gap between the walls to fill.
        opened = self.doc.addObject("Part::Feature", "Opened")
        opened.Shape = smCornerR("None", kfactor=0.4, selEdgeNames=self.edges,
                                 MainObject=self.imported, miter=True, miterGap=1.0)
        openEdges = _bendEdgeNames(opened.Shape)[:2]
        names = []
        for number, (listName, relief) in enumerate(cases):
            weld = "Weld" in relief
            obj = self.doc.addObject("Part::FeaturePython", "OldRelief%d" % number)
            # The properties of the original SMCornerRelief, nothing else.
            obj.addProperty("App::PropertyEnumeration", "ReliefSketch", "Parameters")
            obj.ReliefSketch = lists[listName]
            obj.ReliefSketch = relief
            obj.addProperty("App::PropertyLinkSub", "baseObject", "Parameters")
            obj.baseObject = (opened, openEdges) if weld else (self.imported, self.edges)
            # Larger than the part's old round relief, so every type has something to cut.
            # Weld and Weld-Scaled: the hole's diameter, the same for both.
            obj.addProperty("App::PropertyLength", "Size", "Parameters").Size = (
                1.0 if weld else 5.0)
            obj.addProperty("App::PropertyFloat", "SizeRatio", "Parameters").SizeRatio = (
                1.0 if weld else 2.0)
            obj.addProperty("App::PropertyFloatConstraint", "kfactor", "Parameters")
            obj.kfactor = (0.4, 0.0, 1.0, 0.01)
            obj.addProperty("App::PropertyLink", "Sketch", "Parameters1")
            obj.addProperty("App::PropertyDistance", "XOffset", "Parameters1")
            obj.addProperty("App::PropertyDistance", "YOffset", "Parameters1")
            if relief == "Sketch":
                obj.Sketch = sketch
            obj.Proxy = SheetMetalCornerReliefCmd.SMCornerRelief.__new__(
                SheetMetalCornerReliefCmd.SMCornerRelief)
            obj.Shape = self.imported.Shape
            names.append(obj.Name)
        handle, path = tempfile.mkstemp(suffix=".FCStd")
        os.close(handle)
        try:
            self.doc.saveAs(path)
            FreeCAD.closeDocument(self.doc.Name)
            self.doc = FreeCAD.openDocument(path)
            features = [self.doc.getObject(name) for name in names]
            for obj in features:
                obj.touch()
            self.doc.recompute()
            for obj, (listName, relief) in zip(features, cases):
                with self.subTest(relief=relief, listName=listName):
                    self._recompute(obj)
                    self.assertEqual(obj.ReliefSketch, relief)
                    self.assertFalse(obj.Miter)
                    self.assertEqual(list(obj.getEnumerationsOfProperty("ReliefSketch")),
                                     SheetMetalCornerReliefCmd._reliefTypes)
                    self.assertNotIn("Invalid", obj.State)
                    self.assertTrue(obj.Shape.isValid())
                    self.assertEqual(len(obj.Shape.Solids), 1)
                    before = obj.baseObject[0].Shape
                    added = obj.Shape.cut(before).Volume
                    removed = before.cut(obj.Shape).Volume
                    if "Weld" in relief:
                        self.assertGreater(added, 0.5, "the open corner was not filled")
                    else:
                        self.assertGreater(removed, 0.5, "the relief cuts nothing")
                        self.assertLess(added, 1e-4, "the relief adds material")
            welds = [obj.Shape for obj, (_, relief) in zip(features, cases) if "Weld" in relief]
            self.assertLess(_shapeDifference(*welds), 1e-4,
                            "Weld and Weld-Scaled with the same hole differ")
            shapes = [obj.Shape.copy() for obj in features]
            for obj in features:
                obj.touch()
            self.doc.recompute()
            for obj, shape, (_, relief) in zip(features, shapes, cases):
                with self.subTest(relief=relief, recompute="second"):
                    self.assertNotIn("Invalid", obj.State)
                    self.assertAlmostEqual(obj.Shape.Volume, shape.Volume, 6)
                    self.assertAlmostEqual(obj.Shape.Area, shape.Area, 6)
                    self.assertEqual(len(obj.Shape.Faces), len(shape.Faces))
                    self.assertLess(_shapeDifference(obj.Shape, shape), 1e-4,
                                    "the second recompute changed the shape")
        finally:
            os.remove(path)

    def test_draft_properties_removed(self):
        """Features made with the first miter draft lose its Replace corner / overlap
        properties."""
        obj = self._feature()
        obj.addProperty("App::PropertyBool", "ReplaceCorner", "Parameters")
        obj.addProperty("App::PropertyEnumeration", "OverlapSide", "Parameters")
        obj.addProperty("App::PropertyFloat", "OverlapRatio", "Parameters")
        obj.Proxy.addVerifyProperties(obj)
        for name in ("ReplaceCorner", "OverlapSide", "OverlapRatio"):
            self.assertFalse(hasattr(obj, name), name)

    def test_miter_relief_type_becomes_toggle(self):
        """'Miter' was briefly a relief type; such features turn into Miter = True."""
        obj = self._feature()
        obj.removeProperty("Miter")
        obj.ReliefSketch = ["Circle", "Circle-Scaled", "Square", "Square-Scaled",
                            "Weld", "Weld-Scaled", "Sketch", "Miter"]
        obj.ReliefSketch = "Miter"
        obj.Proxy.addVerifyProperties(obj)
        self.assertTrue(obj.Miter)
        self.assertNotIn("Miter", obj.getEnumerationsOfProperty("ReliefSketch"))

    def test_miter_matches_clean_corner(self):
        """Miter + relief on a damaged (imported) corner equals that on the clean corner."""
        base = TestCornerMiter._walls.__func__(self, 90, 90, 2.0, 1.0)
        clean = self.doc.addObject("Part::Feature", "Clean")
        clean.Shape = base
        self.doc.recompute()
        for gap in (0.0, 1.0):
            with self.subTest(gap=gap), self._artifacts("circle_gap_%s" % gap) as keep:
                self._compareMitered(base, clean, gap, keep)

    def _compareMitered(self, base, clean, gap, keep):
        keep["clean"] = base
        keep["imported"] = self.imported.Shape
        expected = smCornerR(reliefsketch="Circle", size=3.0, kfactor=0.4,
                             selEdgeNames=_bendEdgeNames(base)[:2], MainObject=clean,
                             miter=True, miterGap=gap)
        keep["expected"] = expected
        result = smCornerR(reliefsketch="Circle", size=3.0, kfactor=0.4,
                           selEdgeNames=self.edges, MainObject=self.imported,
                           miter=True, miterGap=gap)
        keep["result"] = result
        _logShape("expected", expected)
        _logShape("result", result)
        self.assertAlmostEqual(result.Volume, expected.Volume, places=3)


def _makeWalls(doc, corner_angle, angles, radius, thk, length=20.0):
    """Plate with a wall on each of the two edges at the corner, with bend `angles`.

    Equal angles: one wall feature on both edges (AutoMiter, like the Tub base shape).
    Different angles: one wall per edge, the second one added on the first one.
    """
    import SheetMetalCmd

    def wall(base, names, angle):
        obj = doc.addObject("Part::FeaturePython", "Wall")
        SheetMetalCmd.SMBendWall(obj, base, names)
        obj.length = length
        obj.radius = radius
        obj.angle = angle
        doc.recompute()
        return obj

    plate = doc.addObject("Part::Feature", "Plate")
    plate.Shape = _plate(corner_angle, thk)
    names = _cornerEdgeNames(plate.Shape, thk)
    if angles[0] == angles[1]:
        return wall(plate, names, angles[0]).Shape.copy()

    first = wall(plate, [names[0]], angles[0])
    done = plate.Shape.getElement(names[0])
    firstDirection = (done.Vertexes[-1].Point - done.Vertexes[0].Point).normalize()
    # The other plate edge at the corner: the one not along the first wall's edge.
    for name in _cornerEdgeNames(first.Shape, thk):
        edge = first.Shape.getElement(name)
        direction = (edge.Vertexes[-1].Point - edge.Vertexes[0].Point).normalize()
        if abs(abs(direction.dot(firstDirection)) - 1) > 1e-6:
            return wall(first, [name], angles[1]).Shape.copy()
    raise RuntimeError("second corner edge not found")


class TestCornerBendAngles(_LoggedTestCase):
    """Miter / relief on corners with various bend angles."""

    # Bend angles in 45 degree steps (90 degrees is covered by TestCornerMiter), one
    # unequal pair, and the extreme case of walls leaning far over the flat face.
    CASES = [  # (name, plate corner angle, bend angles, radius, thickness, rotation)
        ("45-45", 90, (45, 45), 2.0, 1.0, None),
        ("135-135", 90, (135, 135), 2.0, 1.0, None),
        ("90-45", 90, (90, 45), 2.0, 1.0, None),
        ("160-160", 90, (160, 160), 2.0, 1.0, None),
        # Like the side of a hopper (user's edgecase.STP): sharp base corner, one flange
        # folded under the base, the other wall leaning out. The flanges meet far from
        # the plane between the bend lines.
        ("hopper", 70, (135, 70), 2.0, 1.0, None),
    ]
    OVERLAPS = ("None", "Left", "Right")

    @classmethod
    def setUpClass(cls):
        cls.doc = FreeCAD.newDocument(cls.__name__)
        cls.parts = {}
        for name, corner_angle, angles, radius, thk, rotation in cls.CASES:
            try:
                base = _makeWalls(cls.doc, corner_angle, angles, radius, thk)
            except Exception:
                log.error("Fixture %s failed\n%s", name, traceback.format_exc())
                continue
            _logShape("fixture " + name, base)
            outer = radius + thk
            relief = Part.makeCylinder(outer * 0.9, 200, Vector(-outer * 0.3, -outer * 0.3, -100))
            cls.parts[name] = {}
            for variant, shape in (("clean", base), ("round relief", base.cut(relief))):
                shape = _stepRoundtrip(shape)            # Imported part.
                names = _bendEdgeNames(shape)[:2]        # Before rotating: needs +z up.
                if rotation is not None:
                    # Same element names after rotating the whole part in space.
                    shape = shape.copy()
                    for axis, angle in rotation:
                        shape.rotate(Vector(0, 0, 0), axis, angle)
                cls.parts[name][variant] = (shape, names)

    @classmethod
    def tearDownClass(cls):
        FreeCAD.closeDocument(cls.doc.Name)

    def _cases(self):
        for name, *_ in self.CASES:
            if name not in self.parts:
                self.fail("fixture %s could not be built (see log)" % name)
            for variant, (shape, names) in self.parts[name].items():
                yield name, variant, shape, names

    def _imported(self, shape, name):
        obj = self.doc.addObject("Part::Feature", name)
        obj.Shape = shape
        self.doc.recompute()
        return obj

    def _symmetric(self, name):
        """Both walls of case `name` have the same bend."""
        angles = [case[2] for case in self.CASES if case[0] == name][0]
        return angles[0] == angles[1]

    def test_miter(self):
        """Every bend angle, with gap 0 and 1: valid, closed on the miter plane, only the corner
        replaced."""
        for name, variant, shape, names in self._cases():
            for overlap in self.OVERLAPS:
                with self.subTest(case=name, variant=variant, overlap=overlap), \
                        self._artifacts("%s_%s_%s" % (name, variant, overlap)) as keep:
                    keep["input"] = shape
                    self.assertEqual(len(names), 2, "bend edges not found")
                    corner = SMCorner(shape, *[shape.getElement(edgeName)
                                               for edgeName in names])
                    result = self._build(corner, 0.0, overlap)
                    keep["result"] = result
                    self._checkMiter(shape, corner, result, keep, self._symmetric(name))

class TestCornerAngledBase(TestCornerBendAngles):
    """Same tests on corners whose flat base is not square, and on a part rotated in space.

    Also checks that a Square relief follows the bends: its straight edges on the flat
    face run parallel to the bend lines.
    """

    # Flat corner angles in 45 degree steps, one part rotated in space (orientation),
    # and the extreme user case: obtuse corner with walls leaning far over it.
    CASES = [
        ("base-45", 45, (90, 90), 2.0, 1.0, None),
        ("base-135", 135, (90, 90), 2.0, 1.0, None),
        ("base-90-rotated", 90, (90, 90), 2.0, 1.0,
         ((Vector(0, 0, 1), 30.0), (Vector(1, 0, 0), 20.0))),
        ("base-130-bend-160", 130, (160, 160), 2.0, 1.0, None),
    ]

    def test_square_relief_follows_bends(self):
        """Square relief: along each bend a slot straight across the bend.

        On the flat face the relief edges run parallel or perpendicular to a bend line;
        on each flange the relief sides run perpendicular to that flange's bend line.
        """
        for name, variant, shape, names in self._cases():
            imported = self._imported(shape, "Imported")
            with self.subTest(case=name, variant=variant), \
                    self._artifacts("%s_%s_square" % (name, variant)) as keep:
                keep["input"] = shape
                edges = [shape.getElement(edgeName) for edgeName in names]
                corner = SMCorner(shape, *edges)
                # Big enough to reach 1.5 mm past the corner opening into the bends and the
                # flat face, and 1.5 mm onto the flanges. The square is centred on the
                # corner square's centre, which on a sharp base lies far beyond the corner
                # point: half the square must span the centre's distance from both the
                # bend line (across) and the corner point (along) on each leg.
                dev = max(corner.developedLength(leg, 0.4) for leg in corner.legs)
                center = corner.reliefCenter(0.4)
                reach = max(max((center - corner.cornerPoint).dot(leg.alongBend),
                                (center - corner.cornerPoint).dot(leg.towardBend))
                            for leg in corner.legs)
                size = max(5.0, math.sqrt(2.0) * (reach + 1.5))
                log.debug("  square size %.3f (developed bend length %.3f)", size, dev)
                result = smCornerR(reliefsketch="Square", size=size, kfactor=0.4,
                                   selEdgeNames=names, MainObject=imported)
                keep["result"] = result
                self.assertTrue(result.isValid())
                for tool in corner.reliefTools("Square", size, 1.0, 0.4):
                    self.assertFalse(corner._missedPoints(result, tool, 10),
                                     "a relief tool was not cut")
                bendDirection1, bendDirection2 = corner.legs[0].alongBend, corner.legs[1].alongBend
                old_edges = shape.Edges

                def existed(edge):
                    """Edge already in the input (not made by the relief)."""
                    point = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)
                    mid = Part.Vertex(point)
                    for oldEdge in old_edges:
                        box = oldEdge.BoundBox          # A copy: safe to enlarge.
                        box.enlarge(1e-5)
                        if box.isInside(point) and oldEdge.distToShape(mid)[0] < 1e-6:
                            return True
                    return False

                def straight_edges_on(planePoint, planeNormal):
                    """Straight result edges in plane (q, n), near the corner."""
                    found = []
                    for edge in result.Edges:
                        if not isinstance(edge.Curve, Part.Line):
                            continue
                        pts = [vertex.Point for vertex in edge.Vertexes]
                        if any(abs((point - planePoint).dot(planeNormal)) > 1e-4 for point in pts):
                            continue
                        if any((point - corner.cornerPoint).Length > 4 * size for point in pts):
                            continue
                        if any(all((point - corner.cornerPoint).cross(bendDirection).Length
                                   < 1e-4 for point in pts)
                               for bendDirection in (bendDirection1, bendDirection2)):
                            continue      # On a bend line.
                        if existed(edge):
                            continue      # Not made by the relief.
                        found.append(edge)
                    return found

                def direction(edge):
                    return (edge.Vertexes[-1].Point - edge.Vertexes[0].Point).normalize()

                flat = straight_edges_on(corner.cornerPoint, corner.faceNormal)
                for number, edge in enumerate(flat, 1):
                    keep["flat_edge_%d" % number] = edge
                log.debug("  relief edges on the flat face: %d", len(flat))
                self.assertTrue(flat, "relief does not cut the flat face")
                for edge in flat:
                    edgeDirection = direction(edge)
                    aligned = [abs(edgeDirection.dot(bendDirection))
                               for bendDirection in (bendDirection1, bendDirection2)]
                    self.assertTrue(any(alignment > 1 - 1e-6 or alignment < 1e-6
                                        for alignment in aligned),
                                    "flat face edge not along/across a bend: %s"
                                    % _fmt(edgeDirection))
                sides = 0
                for legNumber, leg in enumerate(corner.legs, 1):
                    for faceNumber, (planePoint, planeNormal) in enumerate(
                            _flangePlanes(shape, corner, leg)):
                        for edge in straight_edges_on(planePoint, planeNormal):
                            edgeDirection = direction(edge)
                            if abs(edgeDirection.dot(leg.alongBend)) > 1 - 1e-6:
                                continue  # Along the bend (e.g. top of the relief).
                            if any((vertex.Point - corner.cornerPoint).dot(leg.alongBend) > 1e-4
                                   for vertex in edge.Vertexes):
                                continue  # On the flange extension past the corner,
                                #           where the relief halves meet.
                            sides += 1
                            keep["flange%d_face%d_edge_%d" % (legNumber, faceNumber, sides)] = edge
                            self.assertLess(abs(edgeDirection.dot(leg.alongBend)), 1e-6,
                                            "relief side on flange %d not perpendicular "
                                            "to its bend: %s" % (legNumber, _fmt(edgeDirection)))
                log.debug("  relief side edges on the flanges: %d", sides)
                self.assertTrue(sides, "relief does not reach the flanges")

    def test_user_corners(self):
        """The user's corners (130 deg base, radius 1, thickness 1, 10 mm walls, edges on
        the bottom face) with 45 and 160 deg walls. The 160 deg walls meet about 4.4 mm
        before the corner."""
        for angle in (45, 160):
            with self.subTest(angle=angle), \
                    self._artifacts("user_corner_%d" % angle) as keep:
                shape = _stepRoundtrip(_makeWalls(self.doc, 130, (angle, angle), 1.0, 1.0,
                                                  length=10.0))
                keep["input"] = shape
                names = _bendEdgeNames(shape, top=False)[:2]
                corner = SMCorner(shape, *[shape.getElement(edgeName) for edgeName in names])
                result = self._build(corner, 0.0)
                keep["result"] = result
                self._checkMiter(shape, corner, result, keep)


class _ReliefTests(_LoggedTestCase):
    """Relief types cut into corners, checked the same way with and without the miter.

    Subclasses choose the corner preparation in GAPS: None cuts the relief into the
    part as it is (Miter off), a number miters the corner with that gap first (Miter
    on). Every (corner, variant, mode) is a subtest; failed ones are saved to FAILED_DIR
    with the input, the reference, the result and the removed material.

    Checks for every relief (see `_checkRelief`):
    - valid result, one solid, no sliver faces or edges
    - cut types remove material and add none; Weld adds material
    - the relief cuts into the bends, not only the flat face
    - nothing is removed far from the corner
    - symmetric corners: the same is removed on both sides of the corner's bisector
    - Miter: no material left in the gap
    """

    GAPS = (None,)
    # (name, plate corner angle, bend angles, radius, thickness, rotation)
    CASES = [
        ("90", 90, (90, 90), 2.0, 1.0, None),
        ("45-45", 90, (45, 45), 2.0, 1.0, None),
        ("135-135", 90, (135, 135), 2.0, 1.0, None),
        ("160-160", 90, (160, 160), 2.0, 1.0, None),
        ("90-45", 90, (90, 45), 2.0, 1.0, None),
        ("base-45", 45, (90, 90), 2.0, 1.0, None),
        ("base-135", 135, (90, 90), 2.0, 1.0, None),
        ("base-90-rotated", 90, (90, 90), 2.0, 1.0,
         ((Vector(0, 0, 1), 30.0), (Vector(1, 0, 0), 20.0))),
        ("base-130-bend-160", 130, (160, 160), 2.0, 1.0, None),
        # Inside corners: walls on the notch of an L shaped plate. (Not 135 degrees: there
        # Square size 3 ends 0.001 mm short of where the flange's end plane leaves the
        # outer bend surface, a genuine sliver face of that size.)
        ("inside-90", 270, (90, 90), 2.0, 1.0, None),
        ("inside-120", 270, (120, 120), 2.0, 1.0, None),
    ]
    VARIANTS = ("clean", "round relief")

    setUpClass = classmethod(TestCornerBendAngles.setUpClass.__func__)
    tearDownClass = classmethod(TestCornerBendAngles.tearDownClass.__func__)
    _imported = TestCornerBendAngles._imported
    _symmetric = TestCornerBendAngles._symmetric

    def _cases(self):
        for name, variant, shape, names in TestCornerBendAngles._cases(self):
            if variant in self.VARIANTS:
                yield name, variant, shape, names

    @staticmethod
    def _mode(gap):
        return "no miter" if gap is None else "miter gap %g" % gap

    def _runType(self, relief, size, ratio=1.0):
        """Cut `relief` into every corner, in every mode of GAPS, and check it."""
        wanted = size
        for name, variant, shape, names in self._cases():
            imported = self._imported(shape, "Imported")
            size = _fittingSize(relief, wanted, shape, names)
            for gap in self.GAPS:
                mode = self._mode(gap)
                label = "%s_%s_%s_%s" % (name, variant, mode, relief)
                with self.subTest(case=name, variant=variant, mode=mode, relief=relief), \
                        self._artifacts(label) as keep:
                    keep["input"] = shape
                    log.debug("%s with %s on %s / %s", relief, mode, name, variant)
                    try:
                        result = smCornerR(reliefsketch=relief, size=size, ratio=ratio,
                                           kfactor=0.4, selEdgeNames=names,
                                           MainObject=imported, miter=gap is not None,
                                           miterGap=gap or 0.0)
                    except SheetMetalTools.SMException as error:
                        if _justified(relief, error):
                            continue
                        raise
                    keep["result"] = result
                    _logShape("relief result", result)
                    self._checkRelief(shape, names, result, relief, size, ratio, gap,
                                      keep, symmetric=self._symmetric(name)
                                      and (gap is not None or variant == "clean"))

    def _checkRelief(self, shape, names, result, relief, size, ratio, gap, keep,
                     symmetric):
        """See the class docstring. `symmetric`: the input, as the relief sees it, is
        symmetric about the corner's bisector (a damaged non-square corner is not,
        unless the miter replaced the damage)."""
        from SheetMetalCornerReliefCmd import _halfSpace, _unified
        thk = 1.0
        self.assertTrue(result.isValid(), "invalid result")
        self.assertEqual(len(result.Solids), 1, "%d solids" % len(result.Solids))
        tinyFaces = [face for face in result.Faces if face.Area < 1e-3 * thk * thk]
        shortEdges = [edge for edge in result.Edges if edge.Length < 1e-3 * thk]
        for number, face in enumerate(tinyFaces, 1):
            keep["tiny_face_%d" % number] = face
        for number, edge in enumerate(shortEdges, 1):
            keep["short_edge_%d" % number] = edge
        self.assertFalse(tinyFaces, "%d sliver faces" % len(tinyFaces))
        self.assertFalse(shortEdges, "%d sliver edges" % len(shortEdges))
        # A relief that cuts nothing gives the part back as it is, split faces included.
        if len(result.Faces) != len(shape.Faces) or abs(result.Volume - shape.Volume) > 1e-6:
            self.assertEqual(len(_unified(result).Faces), len(result.Faces),
                             "faces left split (Refine)")

        # What the relief is cut into: the part, or the mitered corner without relief.
        if gap is None:
            corner = SMCorner(shape, *[shape.getElement(edgeName) for edgeName in names])
            reference = shape
        else:
            # Cut reliefs leave the mitered corner closed all around them: the bends meet.
            corner, reference = self._reference(shape, names, gap, closed="Weld" not in relief)
        keep["reference"] = reference
        if "Weld" in relief:
            self._checkWeld(corner, gap, reference, result, relief, size, ratio, keep)
            return
        removed = reference.cut(result)
        added = result.cut(reference)
        keep["removed"] = removed
        if added.Volume > 1e-4:
            keep["added"] = added
        big = 2.0 * (reference.BoundBox.DiagonalLength
                     + (reference.BoundBox.Center - corner.cornerPoint).Length)
        # Nothing removed: `removed` holds no solid, and booleans on it fail (Null shape).
        cutAny = bool(removed.Solids)
        inBends = removed.cut(corner.flatSheet(big)).Volume if cutAny else 0.0
        # Developed bend length (at most half a turn); scaled reliefs grow with it.
        developed = max((leg.cyl.Surface.Radius + thk) * math.pi for leg in corner.legs)
        extent = ratio * 2.0 * developed if "Scaled" in relief else size
        reach = 2.0 * (extent + developed) + 3.0 * thk
        far = removed.cut(Part.makeSphere(reach, corner.cornerPoint)) if cutAny else None
        farVolume = far.Volume if far is not None else 0.0
        if farVolume > 1e-4:
            keep["removed_far_from_corner"] = far
        log.debug("  removed %.6f (%.6f in the bends), added %.6f, removed beyond %.1f mm: "
                  "%.6f", removed.Volume, inBends, added.Volume, reach, farVolume)
        self.assertLess(added.Volume, 1e-4, "relief adds material")
        if gap is None and not self._beyondOpening(corner, relief, size, ratio):
            # The relief does not reach past the corner opening (where the corner square
            # lies in the flat pattern) into
            # a bend or the flat face; at most it cuts the flanges where they run on past
            # the corner point.
            log.debug("  relief within the corner opening")
            return
        # A cut that failed without an error leaves material where the relief is. Points are
        # looked up: booleans can fail the same way and find nothing.
        for number, tool in enumerate(corner.reliefTools(relief, size, ratio, 0.4), 1):
            left = corner._missedPoints(result, tool, 10)
            if left:
                keep["not_cut_%d" % number] = tool
            self.assertFalse(left, "relief tool %d was not cut (%d points)"
                             % (number, len(left)))
            stray = corner._leftFaces(result, tool, 6)
            for face in stray:
                keep["stray_face_%d" % number] = face
            self.assertFalse(stray, "%d faces left inside relief tool %d" % (len(stray), number))
        if gap is None and removed.Volume <= 1e-3:
            # The corner as it is: an old relief may have removed everything the relief
            # would cut already. Then the relief's tools hold none of the part.
            tools = corner.reliefTools(relief, size, ratio, 0.4)
            held = sum(reference.common(tool).Volume for tool in tools)
            log.debug("  relief cuts nothing; part material within its tools: %.6f", held)
            self.assertLess(held, 1e-4, "relief removes nothing, but the part has material "
                            "where it cuts")
            return
        self.assertGreater(removed.Volume, 1e-3, "relief removes nothing")
        self.assertGreater(inBends, 1e-3, "relief does not cut into the bends")
        self.assertLess(farVolume, 1e-4, "material removed far from the corner")
        if symmetric:
            planePoint, planeNormal = corner.miterPlane()
            sides = [removed.common(_halfSpace(planePoint, normal, big)).Volume
                     for normal in (planeNormal, -planeNormal)]
            log.debug("  removed per side of the bisector: %.6f, %.6f", *sides)
            self.assertAlmostEqual(sides[0], sides[1], delta=max(1e-4, max(sides) * 1e-3),
                                   msg="relief not symmetric: %.6f / %.6f" % tuple(sides))
        if gap:
            # The bends meet (closed around the relief): only the walls have a gap.
            self._checkGap(corner, result, keep, weld=True)


    def _checkWeld(self, corner, gap, reference, result, relief, size, ratio, keep):
        """Weld: the corner is filled (the weld tabs add material to the part, or to the
        plain miter, and remove none), the hole (if any) is cut from the filled corner
        and adds nothing, and the gap stays empty. `corner` is the corner of `reference`
        (mitered: it built it)."""
        welded = corner.weld(reference, 0.4)
        keep["welded"] = welded
        self.assertTrue(welded.isValid(), "invalid welded corner")
        self.assertEqual(len(welded.Solids), 1, "%d solids" % len(welded.Solids))
        filled = welded.cut(reference)
        keep["filled"] = filled
        log.debug("  weld fills %.6f", filled.Volume)
        self.assertGreater(filled.Volume, 1e-3, "weld fills nothing")
        self.assertLess(reference.cut(welded).Volume, 1e-4, "weld removes material")
        diameter = ratio if relief == "Weld-Scaled" else size
        removed = welded.cut(result)
        added = result.cut(welded)
        keep["removed"] = removed
        if added.Volume > 1e-4:
            keep["added"] = added
        log.debug("  weld relief removes %.6f, adds %.6f", removed.Volume, added.Volume)
        self.assertLess(added.Volume, 1e-4, "weld relief adds material")
        if diameter > 0:
            self.assertGreater(removed.Volume, 1e-3, "weld relief removes nothing")
        else:
            self.assertLess(removed.Volume, 1e-4, "weld without size removes material")
        if gap:
            self._checkGap(corner, result, keep, weld=True)

    def _reference(self, shape, names, gap, closed=False):
        """(corner, plain miter) of `shape` mitered with `gap`. Every relief type is
        compared with the same plain miter: it is built once per test class (cached on
        the class, whose fixtures `shape` belongs to). Returns a copy of it, as booleans
        can change their input in place."""
        cache = type(self).__dict__.get("_referenceCache")
        if cache is None:
            cache = {}
            type(self)._referenceCache = cache
        key = (id(shape), tuple(names), gap, closed)
        if key not in cache:
            corner = SMCorner(shape, *[shape.getElement(edgeName) for edgeName in names])
            cache[key] = (corner, self._build(corner, gap, closed=closed))
        corner, reference = cache[key]
        return corner, reference.copy()

    @staticmethod
    def _beyondOpening(corner, relief, size, ratio):
        """The relief, in the flat pattern, reaches past the opening the miter leaves at
        the corner into a bend (along the bend from the corner point) or into the flat
        face: it has something to cut there."""
        big = corner.size
        for leg, face in zip(corner.legs, corner.reliefFaces(relief, size, ratio, 0.4)):
            developed = corner.developedLength(leg, 0.4)
            intoLeg = corner._legRect(leg, 1e-6, big, -big, developed)
            if face.common(intoLeg).Area > 1e-6:
                return True
        return False


class TestReliefNoMiter(_ReliefTests):
    """Relief types cut into the corner as it is (Miter off): the same relief code as
    on the mitered corner, without the miter."""

    GAPS = (None,)

    def test_circle(self):
        """Circle relief, Miter off: the cut is clean, reaches into the bends, removes nothing
        far from the corner and is the same on both sides."""
        self._runType("Circle", 3.0)

    def test_square(self):
        """Square relief, Miter off: the cut is clean, reaches into the bends, removes nothing
        far from the corner and is the same on both sides."""
        self._runType("Square", 3.0)

    def test_circle_scaled(self):
        """Circle-Scaled relief, Miter off: the cut is clean, reaches into the bends, removes
        nothing far from the corner and is the same on both sides."""
        self._runType("Circle-Scaled", 0.0, 1.2)

    def test_square_scaled(self):
        """Square-Scaled relief, Miter off: the cut is clean, reaches into the bends, removes
        nothing far from the corner and is the same on both sides."""
        self._runType("Square-Scaled", 0.0, 1.2)

    def test_weld(self):
        """Weld, Miter off: the tabs only add material, the weld hole only removes some, and the
        gap between the walls stays open."""
        self._runType("Weld", 1.0)


    def test_weld_inside_relief(self):
        """Weld on an inside corner whose bends stop short of the corner (a square relief
        there, like the user's inverted part): each leg's tab fills its bend back to the
        corner point (the triangle corner point - bend line point where the bend ends -
        top of the bend there). It only adds material, inside the old relief; with a size
        the hole is cut around the corner point."""
        thk, radius = 1.0, 2.0
        relief = radius + thk + 0.2         # The whole bend width.
        base = _makeWalls(self.doc, 270, (90, 90), radius, thk, length=10.0)
        # The walls lie in the notch (x < 0, y < 0); cut the bends back from the corner.
        box = Part.makeBox(relief, relief, 40, Vector(-relief, -relief, -10))
        shape = base.cut(box)
        imported = self._imported(shape, "InsideRelief")
        names = _bendEdgeNames(shape)[:2]
        for size in (0.0, 1.0):
            with self.subTest(size=size), \
                    self._artifacts("inside_relief_weld_%g" % size) as keep:
                keep["input"] = shape
                result = smCornerR(reliefsketch="Weld", size=size, kfactor=0.4,
                                   selEdgeNames=names, MainObject=imported, miter=False)
                keep["result"] = result
                self.assertTrue(result.isValid())
                self.assertEqual(len(result.Solids), 1)
                self.assertFalse([face for face in result.Faces if face.Area < 1e-3 * thk ** 2],
                                 "sliver faces")
                added = result.cut(shape)
                keep["added"] = added
                self.assertGreater(added.Volume, 1e-2, "weld fills nothing")
                self.assertLess(added.cut(box).Volume, 1e-4, "weld adds outside the relief")
                removed = shape.cut(result)
                if size > 0:
                    self.assertGreater(removed.Volume, 1e-3, "weld hole removes nothing")
                else:
                    self.assertLess(removed.Volume, 1e-4, "weld removes material")


    def test_weld_old_relief(self):
        """Weld on an inside corner with an old round relief: the old hole in the flat face is
        filled up to the weld hole, and the weld hole ends where the bend meets the wall; it
        does not cut a tooth off the bend there."""
        for name, variant, shape, names in self._cases():
            if not name.startswith("inside") or variant != "round relief":
                continue
            for size in (0.0, 1.0):
                with self.subTest(case=name, size=size), \
                        self._artifacts("weld_old_relief_%s_%g" % (name, size)) as keep:
                    keep["input"] = shape
                    source = self._imported(shape, "Imported")
                    result = smCornerR(reliefsketch="Weld", size=size, kfactor=0.4,
                                       selEdgeNames=names, MainObject=source)
                    keep["result"] = result
                    result.check(True)
                    self.assertEqual(len(result.Solids), 1)
                    corner = SMCorner(shape, *[shape.getElement(edge) for edge in names])
                    self.assertTrue(corner._flatOpenings(shape), "no old hole in the fixture")
                    middle = corner.faceNormal * -0.5
                    for turn in range(0, 360, 10):
                        around = FreeCAD.Rotation(corner.faceNormal, turn).multVec(
                            corner.legs[0].alongBend)
                        for distance in (0.7, 1.5, 2.5):
                            point = corner.cornerPoint + around * distance
                            if any((point - corner.cornerPoint).dot(leg.towardBend) < -0.05
                                   for leg in corner.legs):    # On the flat face.
                                self.assertTrue(result.isInside(point + middle, 1e-3, True),
                                                "old hole open at %s" % _fmt(point))
                    for leg in corner.legs:
                        corner._flange(leg)
                        wall = corner._insideReach(leg, atFlange=True)
                        axis = leg.cyl.Surface.Axis
                        center = leg.cyl.Surface.Center
                        center = center + axis * (corner.cornerPoint - center).dot(axis)
                        radial = (corner.cornerPoint - center).normalize()
                        turn = 1 if axis.cross(radial).dot(leg.towardBend) > 0 else -1
                        # Along the bend, just before it meets the wall.
                        start = center + FreeCAD.Rotation(
                            axis, math.degrees(leg.bendAngle) * 0.97 * turn).multVec(
                                radial) * (leg.innerRadius + 0.5)
                        line = Part.makeLine(start - leg.alongBend * wall,
                                             start - leg.alongBend * (wall + 5.0))
                        inside = line.common(result)
                        self.assertEqual(len(inside.Edges), 1, "the bend is cut at the wall")
                        self.assertAlmostEqual(inside.Length, 5.0, delta=1e-3)


class TestReliefMiter(_ReliefTests):
    """Relief types cut into the mitered corner (Miter on), closed and with a gap."""

    GAPS = (0.0, 1.0)

    def test_circle(self):
        """Circle relief, Miter on: the cut is clean, reaches into the bends, removes nothing
        far from the corner and is the same on both sides."""
        self._runType("Circle", 3.0)

    def test_square(self):
        """Square relief, Miter on: the cut is clean, reaches into the bends, removes nothing
        far from the corner and is the same on both sides."""
        self._runType("Square", 3.0)

    def test_circle_scaled(self):
        """Circle-Scaled relief, Miter on: the cut is clean, reaches into the bends, removes
        nothing far from the corner and is the same on both sides."""
        self._runType("Circle-Scaled", 0.0, 1.2)

    def test_square_scaled(self):
        """Square-Scaled relief, Miter on: the cut is clean, reaches into the bends, removes
        nothing far from the corner and is the same on both sides."""
        self._runType("Square-Scaled", 0.0, 1.2)

    def test_weld(self):
        """Weld, Miter on: the tabs only add material, the weld hole only removes some, and the
        gap between the walls stays open."""
        self._runType("Weld", 1.0)

    def test_weld_closed(self):
        """Weld without size: the corner is only filled."""
        self._runType("Weld", 0.0)

    def test_weld_scaled(self):
        """Weld-Scaled: the ratio is the hole's diameter (as in the original code)."""
        self._runType("Weld-Scaled", 0.0, 1.0)

    def test_weld_inside_overlap(self):
        """Inside corners with an overlap: each weld tab's edge goes to where its wall ends (once
        the end of the overlapping wall stayed bare, a slit was left in its bend and the other
        tab came out through it), and no face is left split. With the miter, and welded on the
        mitered part with Miter off."""
        for name, variant, shape, edges in self._cases():
            if not name.startswith("inside") or variant != "clean":
                continue
            part = self.doc.addObject("Part::Feature", "Inside")
            part.Shape = shape
            for overlap, size in (("Left", 0.0), ("Right", 0.0), ("Left", 1.6)):
                corner = SMCorner(shape, *[shape.getElement(edge) for edge in edges])
                plain = corner.build(0.4, overlap)
                mitered = self.doc.addObject("Part::Feature", "Mitered")
                mitered.Shape = plain
                names = [next("Edge%d" % number for number, edge in enumerate(plain.Edges, 1)
                              if edge.isSame(found)) for found in corner.bendEdges(plain)]
                for way in ("built", "miter off"):
                    with self.subTest(name=name, overlap=overlap, size=size, way=way), \
                            self._artifacts("inside_overlap_%s_%s_%g_%s" % (
                                name, overlap, size, way.replace(" ", "_"))) as keep:
                        keep["mitered"] = plain
                        if way == "built":
                            result = smCornerR("Weld", size, kfactor=0.4, selEdgeNames=edges,
                                               MainObject=part, miter=True, miterGap=0.4,
                                               miterOverlap=overlap)
                        else:
                            result = smCornerR("Weld", size, kfactor=0.4, selEdgeNames=names,
                                               MainObject=mitered)
                        keep["result"] = result
                        self.assertTrue(result.isValid())
                        self.assertEqual(len(result.Solids), 1)
                        if way == "built":      # Else a seam to the old bend may stay.
                            self.assertFalse(_splitLeft(result), "split faces")
                        thk = corner.thk
                        for index, leg in enumerate(corner.legs):
                            corner._flange(leg)
                            planePoint, planeNormal = corner.endPlane(index, 0.4, overlap)
                            start = corner._flangeStart(leg)
                            wallEnd = ((start - planePoint).dot(planeNormal)
                                       / leg.alongBend.dot(planeNormal))
                            centre = leg.cyl.Surface.Center
                            centre = centre + leg.alongBend * (
                                corner.cornerPoint - centre).dot(leg.alongBend)
                            radial = (corner.cornerPoint - centre).normalize()
                            # In the bend, a little before the wall: whole up to its end.
                            for depth in (0.1, 0.5, 0.9):
                                angle = leg.bendAngle * 0.98
                                middle = centre + (radial * math.cos(angle) + leg.towardBend
                                                   * math.sin(angle)) * (leg.innerRadius
                                                                         + thk * depth)
                                for along in (0.05, 0.3, 0.7, 1.2, 2.0):
                                    point = middle - leg.alongBend * (wallEnd + along)
                                    self.assertTrue(result.isInside(point, 1e-5, True),
                                                    "leg %d: open %g from the wall's end"
                                                    % (index, along))

    def test_weld_inside_gap(self):
        """Weld on an inside corner mitered with a gap is the same as mitering it first
        (relief None) and welding the result with Miter off: the tabs are not trimmed at
        the gap (a wide one cut off where their edges meet the hole's circle)."""
        for angle in (60, 90, 120):
            shape = _makeWalls(self.doc, 270, (angle, angle), 2.0, 1.0, length=10.0)
            imported = self._imported(shape, "InsideGap")
            names = _bendEdgeNames(shape)[:2]
            for gap in (1.0, 5.0):
                corner = SMCorner(shape, *[shape.getElement(name) for name in names])
                mitered = corner.build(gap)
                bendEdges = corner.bendEdges(mitered)
                miteredNames = ["Edge%d" % number
                                for edge in bendEdges
                                for number, other in enumerate(mitered.Edges, 1)
                                if other.isSame(edge)]
                miteredObject = self._imported(mitered, "InsideGapMitered")
                with self.subTest(angle=angle, gap=gap, check="gap"), \
                        self._artifacts("inside_gap_%d_gap%g" % (angle, gap)) as keep:
                    # Between the walls, from the bends up to their tops (past 90 degrees
                    # they lean over the flat face).
                    keep["result"] = mitered
                    point, normal = corner.seamPlane()
                    top = max(leg.tangent.z for leg in corner.legs) + 1.1
                    inGap = keep["material_in_gap"] = mitered.common(
                        _slab(point, normal, gap - 2e-3, 100.0)).common(
                            Part.makeBox(200, 200, 100, Vector(-100, -100, top)))
                    self.assertLess(inGap.Volume, 1e-6, "material left in the gap")
                for size in (0.0, 2.0):
                    label = "weld_inside_%d_gap%g_size%g" % (angle, gap, size)
                    with self.subTest(angle=angle, gap=gap, size=size), \
                            self._artifacts(label) as keep:
                        keep["input"] = shape
                        result = smCornerR(reliefsketch="Weld", size=size, kfactor=0.4,
                                           selEdgeNames=names, MainObject=imported,
                                           miter=True, miterGap=gap)
                        keep["result"] = result
                        expected = smCornerR(reliefsketch="Weld", size=size, kfactor=0.4,
                                             selEdgeNames=miteredNames,
                                             MainObject=miteredObject, miter=False)
                        keep["expected"] = expected
                        self.assertTrue(result.isValid())
                        self.assertEqual(len(result.Solids), 1)
                        self.assertLess(_shapeDifference(result, expected), 1e-4,
                                        "differs from welding the mitered corner")
                        self.assertFalse([face for face in result.Faces if face.Area < 1e-2],
                                         "sliver faces")
                        # Only the edges of the two tabs: one that ends before its bend is
                        # whole leaves a slot (without a hole the tabs may cross).
                        if size > 0:
                            self.assertLessEqual(len([
                                face for face in result.Faces
                                if isinstance(face.Surface, Part.BSplineSurface)]), 2)

    def test_refine(self):
        """Refine merges the split faces, also where the merged faces need a slightly larger
        tolerance (walls leaning over the flat face). Off: the same part, not merged."""
        for name, angle, base in (("outside", 90, 90), ("inside_120", 120, 270)):
            shape = _makeWalls(self.doc, base, (angle, angle), 2.0, 1.0, length=10.0)
            part = self._imported(shape, "Refine")
            for relief, size in (("None", 0.0), ("Circle", 3.0), ("Weld", 1.0)):
                size = _fittingSize(relief, size, shape, _bendEdgeNames(shape)[:2])
                with self.subTest(case=name, relief=relief), \
                        self._artifacts("refine_%s_%s" % (name, relief)) as keep:
                    merged, split = [smCornerR(
                        relief, size, kfactor=0.4, selEdgeNames=_bendEdgeNames(shape)[:2],
                        MainObject=part, miter=True, miterGap=1.0, refine=refine)
                        for refine in (True, False)]
                    keep["result"], keep["split"] = merged, split
                    for result in (merged, split):
                        self.assertTrue(result.isValid())
                        self.assertEqual(len(result.Solids), 1)
                    self.assertAlmostEqual(merged.Volume, split.Volume, 2)
                    self.assertLess(len(merged.Faces), len(split.Faces) - 5)

    def test_weld_edge_order(self):
        """Weld on a mitered corner does not depend on which bend edge is selected first
        (the original Weld code can)."""
        for corner_angle, angles in ((90, (90, 90)), (70, (135, 70))):
            shape = _makeWalls(self.doc, corner_angle, angles, 2.0, 1.0)
            imported = self._imported(shape, "WeldOrder")
            names = _bendEdgeNames(imported.Shape)[:2]
            for relief, size in (("Weld", 0.0), ("Weld", 1.0)):
                for gap in self.GAPS:
                    with self.subTest(corner=corner_angle, relief=relief, size=size, gap=gap):
                        results = [smCornerR(reliefsketch=relief, size=size, kfactor=0.4,
                                             selEdgeNames=order, MainObject=imported,
                                             miter=True, miterGap=gap)
                                   for order in (names, names[::-1])]
                        difference = _shapeDifference(results[0], results[1])
                        self.assertLess(difference, 1e-4, "result depends on the edge order")

    def test_both_faces_same(self):
        """The relief is drawn in the flat pattern, the result is the same part whichever face of the
        sheet the bend edges are selected on (both legs' bends cut, not one wrapped the
        wrong way)."""
        for corner_angle, angles in ((90, (90, 90)), (70, (135, 70))):
            shape = _makeWalls(self.doc, corner_angle, angles, 2.0, 1.0)
            imported = self._imported(shape, "BothFaces")
            for relief, size, ratio in (("Square-Scaled", 0.0, 1.5), ("Circle", 3.0, 1.0)):
                size = _fittingSize(relief, size, shape, _bendEdgeNames(shape)[:2])
                for gap in self.GAPS:
                    label = "both_faces_%d_%s_gap%g" % (corner_angle, relief, gap)
                    with self.subTest(base=corner_angle, relief=relief, gap=gap), \
                            self._artifacts(label) as keep:
                        results = [smCornerR(relief, size, ratio, kfactor=0.4,
                                             selEdgeNames=_bendEdgeNames(shape, top)[:2],
                                             MainObject=imported, miter=True, miterGap=gap)
                                   for top in (True, False)]
                        keep["top"], keep["bottom"] = results
                        difference = _shapeDifference(results[0], results[1])
                        self.assertLess(difference, 1e-4, "results differ")

    def test_square_reaches_miter(self):
        """Square relief on a mitered corner: on each flange the cut runs from the
        corner point (where the bend ends) all the way to the miter, up to the relief's
        upper edge: no flange material is left in that band."""
        from SheetMetalCornerReliefCmd import _halfSpace, _polygonFace
        for name, variant, shape, names in self._cases():
            if variant != "clean" or name.startswith("inside"):
                continue        # Inside corners: the square lies in the notch.
            imported = self._imported(shape, "Imported")
            for relief, size, ratio in (("Square-Scaled", 0.0, 1.5), ("Square", 3.0, 1.0)):
                size = _fittingSize(relief, size, shape, names)
                with self.subTest(case=name, relief=relief), \
                        self._artifacts("%s_%s_reaches_miter" % (name, relief)) as keep:
                    keep["input"] = shape
                    result = smCornerR(relief, size, ratio, kfactor=0.4, selEdgeNames=names,
                                       MainObject=imported, miter=True, miterGap=0.0)
                    keep["result"] = result
                    corner = SMCorner(shape, *[shape.getElement(edgeName)
                                               for edgeName in names])
                    center = corner.reliefCenter(0.4)
                    for index, leg in enumerate(corner.legs):
                        developed = corner.developedLength(leg, 0.4)
                        centerW = (center - corner.cornerPoint).dot(leg.towardBend)
                        top = centerW + (ratio * developed / 2.0 if "Scaled" in relief
                                         else size / math.sqrt(2.0))
                        band = top - developed - 0.02
                        if band <= 0.0:
                            continue        # The relief does not reach the flange.
                        along = leg.alongBend
                        start = leg.tangent + along * (corner.cornerPoint - leg.tangent).dot(along)
                        region = _polygonFace([
                            start + leg.flangeDir * 0.01, start + leg.flangeDir * band,
                            start + leg.flangeDir * band + along * corner.size,
                            start + leg.flangeDir * 0.01 + along * corner.size]).extrude(
                                leg.flangeNormal * corner.thk)
                        planePoint, planeNormal = corner.limitPlane(index, 0.0)
                        region = region.common(_halfSpace(planePoint, planeNormal, corner.size))
                        left = result.common(region)
                        if left.Volume > 1e-6:
                            keep["left_on_flange_%d" % (index + 1)] = left
                        self.assertLess(left.Volume, 1e-6, "flange %d not cut up to the miter"
                                        % (index + 1))

    def test_closed_around(self):
        """The bends meet all around a small relief, also with a gap between the walls. Points on
        the seam, at every depth of the sheet, are in the material unless the relief is
        there. And the relief's two halves meet on the seam without thin faces."""
        cases = [("70 / 135-70", _makeWalls(self.doc, 70, (135, 70), 2.0, 1.0),
                  "Circle", 3.0, (0.1, 1.0)),
                 ("70 / 135-70", _makeWalls(self.doc, 70, (135, 70), 2.0, 1.0),
                  "Square", 3.0, (1.0,))]
        cases = [(name, shape, _bendEdgeNames(shape, False)[:2], relief, size, gaps)
                 for name, shape, relief, size, gaps in cases]
        for name, variant, shape, names in self._cases():
            if (name, variant) == ("inside-120", "round relief"):
                cases.append((name, shape, names, "Square", 3.0, (0.0, 1.0)))
                cases.append((name, shape, names, "Circle", 3.0, (0.0,)))
            elif (name, variant) == ("90", "clean"):
                cases.append((name, shape, names, "Circle", 1.5, (0.1,)))
        for name, shape, names, relief, size, gaps in cases:
            for gap in gaps:
                with self.subTest(case=name, relief=relief, gap=gap), \
                        self._artifacts("%s_%s_%g" % (name, relief, gap)) as keep:
                    keep["input"] = shape
                    corner = SMCorner(shape, *[shape.getElement(edge) for edge in names])
                    result = corner.buildRelieved(gap, "None", relief, size, 1.0, 0.4)
                    keep["result"] = result
                    result.check(True)
                    self.assertEqual(len(result.Solids), 1)
                    self._checkClosed(corner, result, relief, size, 0.4)
                    thin = [face for face in result.Faces
                            if 2.0 * face.Area / face.OuterWire.Length < 0.03]
                    for number, face in enumerate(thin, 1):
                        keep["thin_face_%d" % number] = face
                    self.assertFalse(thin, "%d thin faces" % len(thin))

    def test_bend_trimmed_curve(self):
        """`bend_solid` wraps the part of a curve an edge covers, not the whole curve."""
        shape = _makeWalls(self.doc, 90, (90, 90), 2.0, 1.0)
        corner = SMCorner(shape, *[shape.getElement(edge)
                                   for edge in _bendEdgeNames(shape, False)[:2]])
        leg = corner.legs[0]
        corner._flange(leg)
        developed = corner.developedLength(leg, 0.4)

        def at(s, w):
            return corner.cornerPoint - leg.alongBend * s + leg.towardBend * w

        curve = Part.BSplineCurve()
        curve.interpolate([at(0.3 * math.sin(w), w) for w in (0.0, 0.9, 1.7, 2.6, developed)])
        ends = Part.makePolygon([at(0.3 * math.sin(developed), developed), at(6, developed),
                                 at(6, 0), at(0, 0)])
        face = Part.Face(Part.Wire([curve.toShape()] + ends.Edges))
        # Cuts the curve in two; both parts keep the whole curve as their geometry.
        cut = face.cut(corner._legRect(leg, -5, 3, 1.0, 2.0))
        solid = corner._bendTool(leg, cut.Faces[0], 0.4, margin=0.0)
        self.assertAlmostEqual(solid.Volume, cut.Area * 2.5 / 2.4, delta=0.02)

    def test_square_ratio_one(self):
        """Square-Scaled with ratio 1 is the opening the miter leaves at the corner: the
        result is the mitered corner without relief (relief type None)."""
        for name, variant, shape, names in self._cases():
            if name.startswith("inside"):
                continue        # The corner square lies in the notch: it cuts the bends.
            imported = self._imported(shape, "Imported")
            for gap in self.GAPS:
                with self.subTest(case=name, variant=variant, gap=gap), \
                        self._artifacts("%s_%s_gap%g_square1" % (name, variant, gap)) as keep:
                    keep["input"] = shape
                    expected = smCornerR(reliefsketch="None", kfactor=0.4, selEdgeNames=names,
                                         MainObject=imported, miter=True, miterGap=gap)
                    keep["expected"] = expected
                    result = smCornerR(reliefsketch="Square-Scaled", size=0.0, ratio=1.0,
                                       kfactor=0.4, selEdgeNames=names, MainObject=imported,
                                       miter=True, miterGap=gap)
                    keep["result"] = result
                    self.assertTrue(result.isValid())
                    difference = expected.cut(result).Volume + result.cut(expected).Volume
                    self.assertLess(difference, 1e-6, "differs from the plain miter")


class TestCornerQuick(_ReliefTests):
    """Quick check: the miter and every relief type, with and without miter, on one
    corner (square plate, walls at 135 degrees), with the same checks as
    TestReliefNoMiter / TestReliefMiter.

    Run alone while working on the code:
        FreeCADCmd -t SMTests.testCornerRelief.TestCornerQuick
    The input is the corner with an old round relief cut in it (as if imported that
    way), so the miter has something to replace. Change CASES to try another corner; add
    "clean" to VARIANTS to also run it on the untouched corner.
    """

    CASES = [("quick-90-135", 90, (135, 135), 2.0, 1.0, None)]
    VARIANTS = ("round relief",)
    GAPS = (None, 0.0, 1.0)
    RELIEFS = [  # (type, size, ratio)
        ("Circle", 3.0, 1.0),
        ("Square", 3.0, 1.0),
        ("Circle-Scaled", 0.0, 1.2),
        ("Square-Scaled", 0.0, 1.2),
        ("Weld", 1.0, 1.0),
    ]

    def test_miter(self):
        """One corner, mitered: valid and closed on the miter plane."""
        for name, variant, shape, names in self._cases():
            with self.subTest(case=name, variant=variant), \
                    self._artifacts("%s_%s_miter" % (name, variant)) as keep:
                keep["input"] = shape
                corner = SMCorner(shape, *[shape.getElement(edgeName) for edgeName in names])
                result = self._build(corner, 0.0)
                keep["result"] = result
                self._checkMiter(shape, corner, result, keep)

    def test_reliefs(self):
        """One corner with every relief type, in every mode."""
        for relief, size, ratio in self.RELIEFS:
            self._runType(relief, size, ratio)
