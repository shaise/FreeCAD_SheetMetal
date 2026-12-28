# #######################################################################
#
#  This program is free software; you can redistribute it and/or
#  modify it under the terms of the GNU Lesser General Public License
#  as published by the Free Software Foundation; either version 2.1 of
#  the License, or (at your option) any later version.
#
# #######################################################################
"""PNG pictures of shapes without a GUI (works in FreeCADCmd): a small z-buffer renderer
with numpy. Used by the corner tests to save pictures of their results."""

import os
import struct
import zlib

import FreeCAD
import numpy as np
import Part

Vector = FreeCAD.Vector

_BACKGROUND = (255, 255, 255)
_MARGIN = 12
_TITLE_HEIGHT = 30     # Of the title line, above the other lines of text.
_COLOR = np.array((150, 185, 215), float)


def writePng(path, image):
    """Write `image` (height x width x 3, uint8) as a PNG file."""
    height, width = image.shape[:2]
    rows = np.hstack([np.zeros((height, 1), np.uint8), image.reshape(height, width * 3)])

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data)))

    # Complete or not there at all, also if the run is stopped.
    with open(path + ".part", "wb") as out:
        out.write(b"\x89PNG\r\n\x1a\n"
                  + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                  + chunk(b"IDAT", zlib.compress(rows.tobytes(), 6)) + chunk(b"IEND", b""))
    os.replace(path + ".part", path)


def _view(meshes, direction, up, pixels, number=0):
    """Picture (pixels x pixels) of `meshes[number]` seen against `direction` (towards the
    viewer), scaled so all of `meshes` would fit."""
    points, triangles, lines = meshes[number]
    toViewer = direction / np.linalg.norm(direction)
    right = np.cross(up, toViewer)
    right /= np.linalg.norm(right)
    frame = np.array([right, np.cross(toViewer, right), toViewer])
    projected = points @ frame.T
    everything = np.vstack([mesh[0] for mesh in meshes]) @ frame.T
    low, high = everything.min(axis=0), everything.max(axis=0)
    scale = (pixels - 24) / max(high[0] - low[0], high[1] - low[1])
    middle = (low + high) / 2.0

    def toScreen(coords):
        screen = (coords - middle) * scale
        return np.column_stack([pixels / 2.0 + screen[:, 0], pixels / 2.0 - screen[:, 1],
                                screen[:, 2]])

    image = np.empty((pixels, pixels, 3), float)
    image[:] = _BACKGROUND
    depth = np.full((pixels, pixels), -1e30)
    corners = toScreen(projected)[triangles]
    edges1, edges2 = corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]
    normals = np.cross(edges1, edges2)
    lengths = np.linalg.norm(normals, axis=1)
    light = np.array((-0.35, -0.5, 0.8))
    light /= np.linalg.norm(light)
    for triangle, normal, length in zip(corners, normals, lengths):
        if length < 1e-9 or abs(normal[2]) < 1e-6 * length:
            continue        # Seen edge on.
        x0, y0 = np.maximum(np.floor(triangle[:, :2].min(axis=0)), 0).astype(int)
        x1, y1 = np.minimum(np.ceil(triangle[:, :2].max(axis=0)) + 1, pixels).astype(int)
        if x0 >= x1 or y0 >= y1:
            continue
        xs, ys = np.meshgrid(np.arange(x0, x1) + 0.5, np.arange(y0, y1) + 0.5)
        inside = np.ones(xs.shape, bool)
        sign = 1.0 if normal[2] > 0 else -1.0
        for k in range(3):
            start, end = triangle[k], triangle[(k + 1) % 3]
            inside &= sign * ((end[0] - start[0]) * (ys - start[1])
                              - (end[1] - start[1]) * (xs - start[0])) >= -1e-6
        z = triangle[0][2] - (normal[0] * (xs - triangle[0][0])
                              + normal[1] * (ys - triangle[0][1])) / normal[2]
        part = depth[y0:y1, x0:x1]
        seen = inside & (z > part)
        part[seen] = z[seen]
        shade = 0.45 + 0.55 * abs(np.dot(normal * sign, light)) / length
        image[y0:y1, x0:x1][seen] = _COLOR * shade
    # The edges, hidden ones left out.
    for line in lines:
        screen = toScreen(line @ frame.T)
        for start, end in zip(screen[:-1], screen[1:]):
            steps = int(max(abs(end - start)[:2])) + 2
            dots = start + (end - start) * np.linspace(0, 1, steps)[:, None]
            columns, rows = dots[:, 0].astype(int), dots[:, 1].astype(int)
            within = (columns > 0) & (rows > 0) & (columns < pixels - 1) & (rows < pixels - 1)
            columns, rows, z = columns[within], rows[within], dots[within, 2]
            # Compared with the nearest surface around it, so silhouettes are drawn too.
            around = np.min([depth[rows + i, columns + j]
                             for i in (-1, 0, 1) for j in (-1, 0, 1)], axis=0)
            visible = z > np.minimum(depth[rows, columns], around + 1e9) - 2.5
            columns, rows = columns[visible], rows[visible]
            image[rows, columns] = image[rows, columns + 1] = 20
    return image.astype(np.uint8)


def _mesh(shape):
    """(points, triangles, edge polylines) of `shape`."""
    points, triangles = shape.tessellate(shape.BoundBox.DiagonalLength / 600.0)
    lines = []
    for edge in shape.Edges:
        count = 2 if isinstance(edge.Curve, Part.Line) else 14
        try:
            lines.append(np.array([list(p) for p in edge.discretize(count)]))
        except Exception:       # A degenerate edge.
            continue
    return np.array([list(p) for p in points]), np.array(triangles), lines


def _written(image, text, x, y, size, color=(60, 60, 60)):
    """Write `text` into `image` at (x, y) (without Pillow: nothing)."""
    try:
        from PIL import Image, ImageDraw, ImageFont
        picture = Image.fromarray(image)
        ImageDraw.Draw(picture).text((x, y), text, fill=color,
                                     font=ImageFont.load_default(size))
        image[:] = np.array(picture)
    except Exception:
        pass


def _framed(views, names, title, color):
    """The pictures `views` side by side, each with its name, in a border of `color` with
    `title` in a bar on top."""
    line, bar, strip = 3, 30, 22
    pixels = views[0].shape[0]
    width = len(views) * (pixels + line) + line
    height = strip + pixels
    image = np.empty((bar + height + line, width, 3), np.uint8)
    image[:] = color
    _written(image, title, 10, 4, 19, (255, 255, 255))
    for number, (view, name) in enumerate(zip(views, names)):
        left = line + number * (pixels + line)
        label = np.full((strip, pixels, 3), 255, np.uint8)
        _written(label, name, 8, 3, 15)
        image[bar:bar + height, left:left + pixels] = np.vstack([label, view])
        if number:      # A thin line between the views.
            image[bar:bar + height, left - line:left] = _BACKGROUND
            image[bar:bar + height, left - 2] = 190
    return image


def titleOf(path):
    """Title of the picture `path`: its file name, number included."""
    return os.path.splitext(os.path.basename(path))[0]


def _writeTitle(head, title):
    head[:_TITLE_HEIGHT] = _BACKGROUND
    _written(head, title, _MARGIN, 6, 19, (0, 0, 0))


def retitle(path):
    """Write the title line of the picture `path` again, after the file was renamed."""
    from PIL import Image
    with Image.open(path) as picture:
        image = np.array(picture.convert("RGB"))
    head = image[:_TITLE_HEIGHT].copy()
    _writeTitle(head, titleOf(path))
    image[:_TITLE_HEIGHT] = head
    writePng(path, image)


def saveCorner(shape, path, corner=None, width=None, pixels=380, before=None, text=()):
    """Save a picture of `shape` seen from outside the corner, from inside, from outside
    below, and straight from the top and the bottom. `before` (the part without the relief)
    adds the same views of it in a row above, in the same scale. `text`: lines written on
    top (the first one larger), each a string or (string, colour). `corner` (SMCorner): show only the part around its corner
    point, up to `width` away along the flat face, with the walls up."""
    up, outward = Vector(0, 0, 1), Vector(-1, -1, 0)
    shapes = [shape] if before is None else [shape, before]
    if corner is not None:
        up = Vector(corner.faceNormal)
        point = corner.cornerPoint
        outward = corner.legs[0].alongBend + corner.legs[1].alongBend
        if corner.inside:
            outward = -outward
        outward.normalize()
        reach = [(vertex.Point - point).dot(up) for vertex in shape.Vertexes]
        if -min(reach) > max(reach):
            up = -up
        if width is not None:
            side = up.cross(outward)
            big = shape.BoundBox.DiagonalLength * 2.0 + 10.0
            corners = [point + outward * i * width + side * j * width - up * big
                       for i, j in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
            column = Part.Face(Part.makePolygon(corners + corners[:1])).extrude(up * 2 * big)
            around = [whole.common(column) for whole in shapes]
            shapes = [part if part.Solids else whole for part, whole in zip(around, shapes)]
    meshes = [_mesh(part) for part in shapes]
    up, outward = np.array(list(up)), np.array(list(outward))
    side = np.cross(up, outward)
    # In the last two the corner points down.
    views = (("outside", outward + side * 0.25 + up * 0.75, up),
             ("inside", -outward + side * 0.25 + up * 0.9, up),
             ("below", outward + side * 0.25 - up * 0.75, up),
             ("top", up, -outward), ("bottom", -up, -outward))
    rows = [("After", 0, (40, 110, 70))]
    if before is not None:
        rows.insert(0, ("Before", 1, (120, 120, 120)))
    names = [name for name, _, _ in views]
    parts = [_framed([_view(meshes, direction, upwards, pixels, number)
                      for _, direction, upwards in views], names, title, color)
             for title, number, color in rows]
    margin = _MARGIN
    header = 14 + 26 * len(text) if text else margin
    total = parts[0].shape[1] + 2 * margin
    space = np.full((margin, total, 3), 255, np.uint8)
    head = np.full((header, total, 3), 255, np.uint8)
    if text:
        _writeTitle(head, text[0])
    for number, line in enumerate(text[1:], 1):
        line, color = (line, (60, 60, 60)) if isinstance(line, str) else line
        _written(head, line, margin, 6 + 26 * number, 17, color)
    picture = [head]
    for part in parts:
        edge = np.full((part.shape[0], margin, 3), 255, np.uint8)
        picture += [np.hstack([edge, part, edge]), space]
    writePng(path, np.vstack(picture))
