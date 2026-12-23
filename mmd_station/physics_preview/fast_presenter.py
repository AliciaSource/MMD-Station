"""Fast display: the model is skinned and drawn by the add-on on the GPU.

Blender neither deforms nor draws the meshes; the runtime hands over the solved pose and
this module uploads one texture of bone matrices per frame. The look is that of a clay
model, the same whatever the materials are, with the parts physics moves in another tint:
what is judged here is movement and shape. A texture only decides where a surface is cut
out. Rigid bodies are drawn as wires where the solver has them.
"""

import ast

import bpy
import gpu
from mathutils import Matrix
import numpy as np

from ..blender_compat import action_fcurves, bone_flags, import_optional_module
from . import pose_math


_BONES_PER_ROW = 256
_PRESENTERS = []
_DRAW_HANDLE = None
_SHADERS = {}

# A surface whose material is nearly gone is not drawn; the rest is drawn solid.
_VISIBLE_OPACITY = 0.3

_MATRIX_SOURCE = """
mat4 matrixAt(float value, out float mark)
{
  int index = int(value + 0.5);
  ivec2 texel = ivec2((index % 256) * 4, index / 256);
  vec4 first = texelFetch(matrixTex, texel, 0);
  mark = first.w;
  return mat4(vec4(first.xyz, 0.0),
              texelFetch(matrixTex, texel + ivec2(1, 0), 0),
              texelFetch(matrixTex, texel + ivec2(2, 0), 0),
              texelFetch(matrixTex, texel + ivec2(3, 0), 0));
}
"""

_LINEAR_SOURCE = """
/* The viewport overlay target is sRGB encoded, so it takes linear values. */
vec3 linearFromDisplay(vec3 color)
{
  vec3 low = color / 12.92;
  vec3 high = pow((max(color, vec3(0.0)) + 0.055) / 1.055, vec3(2.4));
  return mix(low, high, step(vec3(0.04045), color));
}
"""

_SURFACE_VERTEX_SOURCE = _MATRIX_SOURCE + """
void main()
{
  float mark;
  mat4 skin = matrixAt(bidx0.x, mark) * bwgt0.x + matrixAt(bidx0.y, mark) * bwgt0.y
            + matrixAt(bidx0.z, mark) * bwgt0.z + matrixAt(bidx0.w, mark) * bwgt0.w;
  float total = bwgt0.x + bwgt0.y + bwgt0.z + bwgt0.w;
#ifdef WIDE_SKIN
  skin += matrixAt(bidx1.x, mark) * bwgt1.x + matrixAt(bidx1.y, mark) * bwgt1.y
        + matrixAt(bidx1.z, mark) * bwgt1.z + matrixAt(bidx1.w, mark) * bwgt1.w;
  total += bwgt1.x + bwgt1.y + bwgt1.z + bwgt1.w;
#endif
  vec4 position = vec4(pos, 1.0);
  vec3 normal = nrm;
  if (total > 0.0) {
    position = skin * position;
    normal = mat3(skin) * normal;
  }
  viewNormal = mat3(modelView) * normal;
  viewPosition = (modelView * position).xyz;
  texCoord = uv;
  freedom = loose;
  gl_Position = projection * vec4(viewPosition, 1.0);
}
"""

_SURFACE_FRAGMENT_SOURCE = _LINEAR_SOURCE + """
void main()
{
  vec3 normal = normalize(viewNormal);
  if (!gl_FrontFacing) {
    normal = -normal;
  }
  /* How the surface bends across the screen: light ridges, dark folds. */
  float pixel = max(length(fwidth(viewPosition)), 1.0e-7);
  float bend = (dFdx(normal).x + dFdy(normal).y) / pixel;
  if (surface.y > 0.5 && texture(cutoutTex, texCoord).a < 0.5) {
    discard;
  }
  vec3 toEye = projection[3][3] > 0.5 ? vec3(0.0, 0.0, 1.0) : normalize(-viewPosition);
  float facing = clamp(dot(normal, toEye), 0.0, 1.0);
  vec3 keyDirection = normalize(vec3(-0.45, 0.62, 0.64));
  float key = dot(normal, keyDirection) * 0.5 + 0.5;
  float fill = clamp(dot(normal, normalize(vec3(0.75, 0.05, 0.45))), 0.0, 1.0);
  float shine = pow(clamp(dot(normal, normalize(keyDirection + toEye)), 0.0, 1.0), 26.0);
  float edge = pow(1.0 - facing, 3.0);
  vec3 clay = mix(vec3(0.83, 0.785, 0.745), vec3(0.60, 0.715, 0.87), clamp(freedom, 0.0, 1.0) * tint);
  vec3 shade = mix(vec3(0.33, 0.32, 0.37), vec3(1.02, 1.0, 0.97), smoothstep(0.08, 0.98, key));
  shade += vec3(0.07, 0.085, 0.11) * fill;
  shade *= 1.0 + clamp(bend * ridge, -0.22, 0.10);
  vec3 color = clay * shade * surface.x;
  color += vec3(0.10, 0.10, 0.095) * shine;
  color = mix(color, color * 0.72 + vec3(0.02, 0.025, 0.035), edge * 0.6);
  fragColor = vec4(linearFromDisplay(clamp(color, 0.0, 1.0)), 1.0);
}
"""

# Every segment is a quad facing the screen, so its width is the same on every GPU.
_LINE_VERTEX_SOURCE = _MATRIX_SOURCE + """
void main()
{
  float mark;
  mat4 toWorld = modelMatrix * matrixAt(slot, mark);
  mat4 toClip = viewProjection * toWorld;
  vec4 here = toClip * vec4(pos, 1.0);
  vec4 there = toClip * vec4(other, 1.0);
  if (mark < -0.5) {
    lineColor = vec4(0.0);
    gl_Position = vec4(2.0, 2.0, 2.0, 1.0);
    return;
  }
  if (here.w > 0.0 && there.w <= 0.0) {
    there = mix(here, there, here.w / (here.w - there.w) * 0.999);
  }
  vec2 along = (there.xy / there.w - here.xy / here.w) * screen.xy;
  float size = length(along);
  vec2 across = size > 1.0e-6 ? vec2(-along.y, along.x) / size : vec2(0.0);
  here.xy += across * side * screen.z / screen.xy * here.w;
  lineColor = mark < 0.5 ? color0 : (mark < 1.5 ? color1 : color2);
  gl_Position = here;
}
"""

_LINE_FRAGMENT_SOURCE = _LINEAR_SOURCE + """
void main()
{
  fragColor = vec4(linearFromDisplay(lineColor.rgb), lineColor.a * screen.w);
}
"""

# Bone-following, physics, physics with the position of the bone.
_RIGID_COLORS = ((0.36, 0.86, 0.45, 1.0), (1.0, 0.45, 0.36, 1.0), (1.0, 0.80, 0.28, 1.0))


def _surface_shader(wide):
    shader = _SHADERS.get(("SURFACE", wide))
    if shader is not None:
        return shader
    info = gpu.types.GPUShaderCreateInfo()
    if wide:
        info.define("WIDE_SKIN", "1")
    info.push_constant("MAT4", "projection")
    info.push_constant("MAT4", "modelView")
    # Lightness, whether a texture cuts it out.
    info.push_constant("VEC2", "surface")
    info.push_constant("FLOAT", "tint")
    info.push_constant("FLOAT", "ridge")
    info.sampler(0, "FLOAT_2D", "matrixTex")
    info.sampler(1, "FLOAT_2D", "cutoutTex")
    info.vertex_in(0, "VEC3", "pos")
    info.vertex_in(1, "VEC3", "nrm")
    info.vertex_in(2, "VEC2", "uv")
    info.vertex_in(3, "FLOAT", "loose")
    info.vertex_in(4, "VEC4", "bidx0")
    info.vertex_in(5, "VEC4", "bwgt0")
    if wide:
        info.vertex_in(6, "VEC4", "bidx1")
        info.vertex_in(7, "VEC4", "bwgt1")
    interface = gpu.types.GPUStageInterfaceInfo("mmd_station_surface_iface")
    interface.smooth("VEC3", "viewNormal")
    interface.smooth("VEC3", "viewPosition")
    interface.smooth("VEC2", "texCoord")
    interface.smooth("FLOAT", "freedom")
    info.vertex_out(interface)
    info.fragment_out(0, "VEC4", "fragColor")
    info.vertex_source(_SURFACE_VERTEX_SOURCE)
    info.fragment_source(_SURFACE_FRAGMENT_SOURCE)
    shader = _SHADERS["SURFACE", wide] = gpu.shader.create_from_info(info)
    return shader


def _line_shader():
    shader = _SHADERS.get("LINE")
    if shader is not None:
        return shader
    info = gpu.types.GPUShaderCreateInfo()
    info.push_constant("MAT4", "viewProjection")
    info.push_constant("MAT4", "modelMatrix")
    info.push_constant("VEC4", "color0")
    info.push_constant("VEC4", "color1")
    info.push_constant("VEC4", "color2")
    # Viewport size, line width, opacity.
    info.push_constant("VEC4", "screen")
    info.sampler(0, "FLOAT_2D", "matrixTex")
    info.vertex_in(0, "VEC3", "pos")
    info.vertex_in(1, "VEC3", "other")
    info.vertex_in(2, "FLOAT", "side")
    info.vertex_in(3, "FLOAT", "slot")
    interface = gpu.types.GPUStageInterfaceInfo("mmd_station_line_iface")
    interface.flat("VEC4", "lineColor")
    info.vertex_out(interface)
    info.fragment_out(0, "VEC4", "fragColor")
    info.vertex_source(_LINE_VERTEX_SOURCE)
    info.fragment_source(_LINE_FRAGMENT_SOURCE)
    shader = _SHADERS["LINE"] = gpu.shader.create_from_info(info)
    return shader


def _matrix_texture(matrices, marks=None):
    """Affine matrices as a texture, a mark of each in the corner that is always 0."""
    count = len(matrices)
    rows = max(-(-count // _BONES_PER_ROW), 1)
    data = np.zeros((rows * _BONES_PER_ROW, 16), dtype=np.float32)
    data[:count] = matrices.transpose(0, 2, 1).reshape(count, 16)
    data[:count, 3] = 0.0 if marks is None else marks
    flat = data.ravel()
    return gpu.types.GPUTexture(
        (_BONES_PER_ROW * 4, rows),
        format="RGBA32F",
        data=gpu.types.Buffer("FLOAT", len(flat), flat),
    )


def _vertex_buffer(**attributes):
    layout = gpu.types.GPUVertFormat()
    for name, values in attributes.items():
        layout.attr_add(
            id=name,
            comp_type="F32",
            len=1 if values.ndim == 1 else values.shape[1],
            fetch_mode="FLOAT",
        )
    buffer = gpu.types.GPUVertBuf(format=layout, len=len(next(iter(attributes.values()))))
    for name, values in attributes.items():
        buffer.attr_fill(id=name, data=np.ascontiguousarray(values, dtype=np.float32))
    return buffer


def _index_buffer(triangles):
    return gpu.types.GPUIndexBuf(
        type="TRIS", seq=np.ascontiguousarray(triangles, dtype=np.int32)
    )


class _Segments:
    """Line segments that each move with one matrix of a texture."""

    def __init__(self, starts, ends, slots):
        count = len(starts)
        corners = np.arange(count * 4, dtype=np.int32).reshape(-1, 4)
        self.batch = gpu.types.GPUBatch(
            type="TRIS",
            buf=_vertex_buffer(
                pos=np.stack((starts, starts, ends, ends), axis=1).reshape(-1, 3),
                other=np.stack((ends, ends, starts, starts), axis=1).reshape(-1, 3),
                side=np.tile(np.array((1.0, -1.0, -1.0, 1.0), dtype=np.float32), count),
                slot=np.repeat(np.asarray(slots, dtype=np.float32), 4),
            ),
            elem=_index_buffer(corners[:, (0, 1, 2, 2, 1, 3)].reshape(-1, 3)),
        )

    def draw(self, texture, view_projection, model_matrix, colors, width, opacity):
        shader = _line_shader()
        shader.bind()
        shader.uniform_float("viewProjection", view_projection)
        shader.uniform_float("modelMatrix", model_matrix)
        for index, color in enumerate(colors):
            shader.uniform_float(f"color{index}", color)
        viewport = gpu.state.viewport_get()
        pixel = bpy.context.preferences.system.pixel_size
        shader.uniform_float("screen", (viewport[2], viewport[3], width * pixel, opacity))
        shader.uniform_sampler("matrixTex", texture)
        self.batch.draw(shader)


def _cutout_texture(material):
    """The base texture of a material that has transparent places."""
    tree = material.node_tree if material is not None else None
    if tree is None:
        return None
    node = tree.nodes.get("mmd_base_tex")
    image = getattr(node, "image", None)
    if image is None:
        image = next(
            (node.image for node in tree.nodes if node.type == "TEX_IMAGE" and node.image), None
        )
    if image is None or image.alpha_mode == "NONE" or image.size[0] == 0:
        return None
    if image.depth not in {32, 64, 128}:
        return None
    return gpu.texture.from_image(image)


def _opacity(material):
    if material is None:
        return 1.0
    from ..mmd_morph_editor import _existing_output_bridges

    for bridge in _existing_output_bridges(material):
        return float(bridge.inputs["Opacity"].default_value)
    mmd = getattr(material, "mmd_material", None)
    return 1.0 if mmd is None else float(mmd.alpha)


def _vertex_influences(obj, bone_index, limit):
    count = len(obj.data.vertices)
    indices = np.zeros((count, limit), dtype=np.float32)
    weights = np.zeros((count, limit), dtype=np.float32)
    group_bone = [bone_index.get(group.name, -1) for group in obj.vertex_groups]
    most = 0
    for vertex in obj.data.vertices:
        items = [
            (element.weight, group_bone[element.group])
            for element in vertex.groups
            if element.weight > 0.0 and group_bone[element.group] >= 0
        ]
        if not items:
            continue
        if len(items) > most:
            most = len(items)
        if len(items) > limit:
            items.sort(reverse=True)
            del items[limit:]
        total = sum(weight for weight, _bone in items)
        row = vertex.index
        for slot, (weight, bone) in enumerate(items):
            indices[row, slot] = bone
            weights[row, slot] = weight / total
    return indices, weights, most


_ARITHMETIC = (
    ast.Expression, ast.BinOp, ast.UnaryOp, ast.Name, ast.Load, ast.Constant,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.USub, ast.UAdd,
)


class _ShapeKeys:
    """The shape key values of one mesh, and its vertices moved by them.

    Blender does not evaluate the keys of a hidden mesh, so their F-curves and the
    drivers of mmd_tools' morph binding are evaluated here."""

    def __init__(self, obj):
        self.name = obj.name
        self.count = len(obj.data.vertices)
        reference = self.keys.reference_key
        self.reference = self._coordinates(reference)
        self.reference_index = self.keys.key_blocks.find(reference.name)
        self.moves = {}
        self.values = None
        self.driven = tuple(self._drivers())

    @property
    def keys(self):
        # Looked up every time: undo replaces the datablock.
        return bpy.data.objects[self.name].data.shape_keys

    def _coordinates(self, block):
        values = np.empty(self.count * 3, dtype=np.float32)
        block.data.foreach_get("co", values)
        return values.reshape(-1, 3)

    def _index(self, data_path):
        if not data_path.startswith('key_blocks["') or not data_path.endswith('"].value'):
            return -1
        return self.keys.key_blocks.find(bpy.utils.unescape_identifier(data_path[12:-8]))

    def _drivers(self):
        animation = self.keys.animation_data
        for curve in animation.drivers if animation is not None else ():
            index = self._index(curve.data_path)
            driver = curve.driver
            if index < 0 or curve.mute or driver.type != "SCRIPTED":
                continue
            if any(
                variable.type != "SINGLE_PROP"
                or not isinstance(variable.targets[0].id, bpy.types.Object)
                for variable in driver.variables
            ):
                continue
            tree = ast.parse(driver.expression.strip(), mode="eval")
            if not all(isinstance(node, _ARITHMETIC) for node in ast.walk(tree)):
                continue
            sources = tuple(
                (variable.name, variable.targets[0].id.name, variable.targets[0].data_path)
                for variable in driver.variables
            )
            yield index, compile(tree, "<driver>", "eval"), sources

    def read(self, frame):
        """Take the values of a frame; returns whether they changed."""
        keys = self.keys
        blocks = keys.key_blocks
        values = np.empty(len(blocks), dtype=np.float32)
        blocks.foreach_get("value", values)
        animation = keys.animation_data
        if animation is not None:
            for curve in action_fcurves(animation.action, animation):
                index = self._index(curve.data_path)
                if index >= 0 and not curve.mute:
                    values[index] = curve.evaluate(frame)
            for index, code, sources in self.driven:
                names = {
                    name: float(bpy.data.objects[owner].path_resolve(path))
                    for name, owner, path in sources
                }
                values[index] = eval(code, {"__builtins__": {}}, names)
        muted = np.empty(len(values), dtype=bool)
        blocks.foreach_get("mute", muted)
        values[muted] = 0.0
        values[self.reference_index] = 0.0
        if self.values is not None and np.array_equal(values, self.values):
            return False
        self.values = values
        return True

    def positions(self):
        result = self.reference.copy()
        for index in np.flatnonzero(np.abs(self.values) > 1.0e-6):
            move = self.moves.get(index)
            if move is None:
                block = self.keys.key_blocks[int(index)]
                offsets = self._coordinates(block) - self._coordinates(block.relative_key)
                rows = np.flatnonzero(np.abs(offsets).max(axis=1) > 1.0e-7)
                move = self.moves[index] = rows, offsets[rows]
            rows, offsets = move
            result[rows] += offsets * self.values[index]
        return result


class _Surface:
    """One mesh on the GPU. Its positions are a buffer of their own, which is replaced
    when a shape key moves; everything else stays."""

    def __init__(self, obj, layout, loose, to_armature, wide, influences):
        mesh = obj.data
        indices, weights = influences
        matrix = to_armature @ np.array(obj.matrix_world, dtype=np.float64)
        self.rotation = matrix[:3, :3].T.astype(np.float32)
        self.translation = matrix[:3, 3].astype(np.float32)
        corners = len(mesh.loops)
        corner_vertex = np.empty(corners, dtype=np.int32)
        mesh.loops.foreach_get("vertex_index", corner_vertex)
        normals = np.empty(corners * 3, dtype=np.float32)
        mesh.corner_normals.foreach_get("vector", normals)
        turn = matrix[:3, :3] / np.linalg.norm(matrix[:3, :3], axis=0)
        normals = (normals.reshape(-1, 3).astype(np.float64) @ turn.T).astype(np.float32)
        uv = np.zeros(corners * 2, dtype=np.float32)
        if len(mesh.uv_layers):
            mesh.uv_layers[0].data.foreach_get("uv", uv)
        uv = uv.reshape(-1, 2)
        # Corners that share vertex, UV and normal become one GPU vertex.
        key = np.empty((corners, 6), dtype=np.float32)
        key[:, 0] = corner_vertex
        key[:, 1:3] = uv
        key[:, 3:6] = normals
        packed = np.ascontiguousarray(key).view(
            np.dtype((np.void, key.dtype.itemsize * key.shape[1]))
        ).ravel()
        _unique, first, inverse = np.unique(packed, return_index=True, return_inverse=True)
        self.vertices = corner_vertex[first]
        indices = indices[self.vertices]
        weights = weights[self.vertices]
        share = np.where(
            weights > 0.0, loose[indices.astype(np.int64)] * weights, 0.0
        ).sum(axis=1)
        attributes = {
            "nrm": normals[first],
            "uv": uv[first],
            "loose": share,
            "bidx0": indices[:, :4],
            "bwgt0": weights[:, :4],
        }
        if wide:
            attributes["bidx1"] = indices[:, 4:]
            attributes["bwgt1"] = weights[:, 4:]
        self.fixed = _vertex_buffer(**attributes)
        mesh.calc_loop_triangles()
        loops = np.empty(len(mesh.loop_triangles) * 3, dtype=np.int32)
        slots = np.empty(len(mesh.loop_triangles), dtype=np.int32)
        mesh.loop_triangles.foreach_get("loops", loops)
        mesh.loop_triangles.foreach_get("material_index", slots)
        triangles = inverse.ravel()[loops].astype(np.int32).reshape(-1, 3)
        self.parts = []
        for slot in np.unique(slots):
            material = mesh.materials[int(slot)] if int(slot) < len(mesh.materials) else None
            self.parts.append(
                (material.name if material else None, _index_buffer(triangles[slots == slot]))
            )
        keys = mesh.shape_keys
        self.shape_keys = _ShapeKeys(obj) if keys is not None and keys.use_relative else None
        if self.shape_keys is None:
            local = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
            mesh.vertices.foreach_get("co", local)
            self._place(local.reshape(-1, 3))
        else:
            self.follow_shape_keys(bpy.context.scene.frame_current_final)

    def _place(self, local):
        positions = _vertex_buffer(pos=(local @ self.rotation + self.translation)[self.vertices])
        self.batches = []
        for _material, triangles in self.parts:
            batch = gpu.types.GPUBatch(type="TRIS", buf=self.fixed, elem=triangles)
            batch.vertbuf_add(positions)
            self.batches.append(batch)

    def follow_shape_keys(self, frame):
        if self.shape_keys is not None and self.shape_keys.read(frame):
            self._place(self.shape_keys.positions())


class FastPresenter:
    """GPU copy of one model, fed with solved armature-space pose matrices."""

    def __init__(self, session, meshes):
        self.armature_name = session.armature_name
        self.layout = session.pose_layout
        self.rest_inverse = np.linalg.inv(self.layout.rest)
        self.texture = None
        self.rigid_texture = None
        self.ticks = 0
        self._live = None
        self._build_surfaces(session, meshes)
        self._build_rigids(session)
        self._build_bones(session)
        self.submit(pose_math.read_pose_matrices(session.armature.pose.bones))
        _register(self)

    def _build_surfaces(self, session, meshes):
        to_armature = np.array(session.armature.matrix_world.inverted_safe(), dtype=np.float64)
        loose = np.zeros(self.layout.count, dtype=np.float32)
        loose[self.layout.descendants(session.driver_indices)] = 1.0
        influences = [_vertex_influences(obj, self.layout.index, 8) for obj in meshes]
        self.wide = max((most for _indices, _weights, most in influences), default=0) > 4
        self.surfaces = [
            _Surface(obj, self.layout, loose, to_armature, self.wide, (indices, weights))
            for obj, (indices, weights, _most) in zip(meshes, influences)
        ]
        self.cutouts = {
            name: _cutout_texture(bpy.data.materials.get(name) if name else None)
            for surface in self.surfaces
            for name, _triangles in surface.parts
        }
        # Neighbouring parts differ a little in lightness.
        self.lightness = {
            name: 0.955 + 0.09 * ((index * 0.61803) % 1.0)
            for index, name in enumerate(self.cutouts)
        }
        self._read_opacities()

    def _read_opacities(self):
        self.shown = {
            name
            for name in self.cutouts
            if _opacity(bpy.data.materials.get(name) if name else None)
            >= _VISIBLE_OPACITY
        }

    def _build_rigids(self, session):
        starts, ends, slots = [], [], []
        for slot, rigid in enumerate(session.rigids):
            mesh = rigid.data
            positions = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
            mesh.vertices.foreach_get("co", positions)
            edges = np.empty(len(mesh.edges) * 2, dtype=np.int32)
            mesh.edges.foreach_get("vertices", edges)
            points = positions.reshape(-1, 3)[edges.reshape(-1, 2)]
            points = points * np.array(session.rigid_debug_scales[slot], dtype=np.float32)
            starts.append(points[:, 0])
            ends.append(points[:, 1])
            slots.append(np.full(len(points), slot, dtype=np.float32))
        self.rigid_marks = np.array(session.rigid_modes, dtype=np.float32)
        self.rigid_lines = _Segments(
            np.concatenate(starts), np.concatenate(ends), np.concatenate(slots)
        )

    def _build_bones(self, session):
        bones = session.armature.data.bones
        lengths = np.empty(len(bones), dtype=np.float32)
        bones.foreach_get("length", lengths)
        ends = np.zeros((len(bones), 3), dtype=np.float32)
        ends[:, 1] = lengths
        self.bone_lines = _Segments(np.zeros_like(ends), ends, np.arange(len(bones)))
        self.physics_bones = np.zeros(self.layout.count, dtype=bool)
        self.physics_bones[session.driver_indices] = True

    def follow_scene(self, scene):
        """What the drawn model takes from Blender besides the pose."""
        frame = scene.frame_current_final
        for surface in self.surfaces:
            surface.follow_shape_keys(frame)
        self.ticks += 1
        if self.ticks % 12 == 0:
            self._read_opacities()

    def submit(self, pose):
        """``pose``: solved armature-space matrices, one row per pose bone."""
        self.texture = _matrix_texture(pose @ self.rest_inverse)

    def submit_rigids(self, matrices):
        """``matrices``: world matrices of the rigid bodies, without their scale."""
        self.rigid_texture = _matrix_texture(matrices, self.rigid_marks)

    def follow(self, resolver, driver_locals):
        """While a resolver is set, every draw takes the pose Blender has just
        evaluated and carries these physics results onto it, so the mesh is where the
        bones are drawn. Without one, the submitted pose is shown as it is."""
        self._live = None if resolver is None else (resolver, driver_locals)

    def draw(self, context, region_data):
        armature = bpy.data.objects.get(self.armature_name)
        if armature is None:
            return
        settings = context.scene.surface_proxy_creator
        content = settings.preview_fast_content
        if content != "RIGIDS":
            self._draw_surfaces(armature, region_data, settings.preview_fast_tint)
        if content != "MESH" and self.rigid_texture is not None:
            self._draw_rigids(region_data, content)
        overlay = context.space_data.overlay
        if (
            armature.mode == "POSE"
            and armature.show_in_front
            and overlay.show_overlays
            and overlay.show_bones
            and armature.visible_get()
        ):
            self._draw_bones(armature, region_data)

    def _draw_surfaces(self, armature, region_data, tint):
        if self._live is not None:
            resolver, driver_locals = self._live
            pose = pose_math.read_pose_matrices(armature.pose.bones)
            if len(pose) == self.layout.count:
                self.submit(resolver.resolve_relative(pose, driver_locals))
        gpu.state.depth_test_set("LESS_EQUAL")
        gpu.state.depth_mask_set(True)
        gpu.state.blend_set("NONE")
        shader = _surface_shader(self.wide)
        shader.bind()
        shader.uniform_float("projection", region_data.window_matrix)
        shader.uniform_float("modelView", region_data.view_matrix @ armature.matrix_world)
        shader.uniform_float("tint", 1.0 if tint else 0.0)
        # Bends of a few millimetres on a model of usual size.
        shader.uniform_float("ridge", 0.0035)
        shader.uniform_sampler("matrixTex", self.texture)
        for surface in self.surfaces:
            for (name, _triangles), batch in zip(surface.parts, surface.batches):
                if name not in self.shown:
                    continue
                cutout = self.cutouts[name]
                shader.uniform_float(
                    "surface", (self.lightness[name], 0.0 if cutout is None else 1.0)
                )
                shader.uniform_sampler("cutoutTex", self.texture if cutout is None else cutout)
                batch.draw(shader)

    def _draw_rigids(self, region_data, content):
        gpu.state.depth_mask_set(False)
        gpu.state.blend_set("ALPHA")
        # Faint where something is in front, so that a body inside the model is seen.
        passes = (("GREATER", 0.28), ("LESS_EQUAL", 0.95))
        for depth_test, opacity in passes:
            gpu.state.depth_test_set(depth_test)
            self.rigid_lines.draw(
                self.rigid_texture,
                region_data.perspective_matrix,
                Matrix.Identity(4),
                _RIGID_COLORS,
                1.0 if content == "BOTH" else 1.3,
                opacity,
            )

    def _draw_bones(self, armature, region_data):
        """Bones that Blender draws in front are covered by a mesh drawn afterwards, so
        they are drawn again as sticks, where they are picked."""
        pose_bones = armature.pose.bones
        pose = pose_math.read_pose_matrices(pose_bones)
        if len(pose) != self.layout.count:
            return
        marks = bone_marks(armature)
        marks[self.physics_bones & (marks < 0.5)] = -1.0
        theme = bpy.context.preferences.themes[0].view_3d
        gpu.state.depth_test_set("NONE")
        gpu.state.blend_set("ALPHA")
        self.bone_lines.draw(
            _matrix_texture(pose, marks),
            region_data.perspective_matrix,
            armature.matrix_world,
            ((0.12, 0.13, 0.15, 0.55), (*theme.bone_pose, 1.0), (*theme.bone_pose_active, 1.0)),
            1.5,
            1.0,
        )

    def close(self):
        _unregister(self)


def bone_marks(armature):
    """-1 for a hidden bone, 1 for a selected one, 2 for the active one, else 0."""
    bones = armature.data.bones
    selected, hidden = bone_flags(armature)
    marks = selected.astype(np.float32)
    active = bones.active
    if active is not None and armature.mode == "POSE":
        index = bones.find(active.name)
        if selected[index]:
            marks[index] = 2.0
    collections = armature.data.collections_all
    if any(not collection.is_visible_effectively for collection in collections):
        shown = {
            bone.name
            for collection in collections
            if collection.is_visible_effectively
            for bone in collection.bones
        }
        filed = {bone.name for collection in collections for bone in collection.bones}
        for index, bone in enumerate(bones):
            if bone.name in filed and bone.name not in shown:
                hidden[index] = True
    marks[hidden] = -1.0
    return marks


def _draw():
    context = bpy.context
    region_data = getattr(context, "region_data", None)
    if not _PRESENTERS or region_data is None:
        return
    try:
        for presenter in tuple(_PRESENTERS):
            presenter.draw(context, region_data)
    finally:
        gpu.state.blend_set("NONE")
        gpu.state.depth_mask_set(False)
        gpu.state.depth_test_set("NONE")


def _register(presenter):
    global _DRAW_HANDLE
    _PRESENTERS.append(presenter)
    if _DRAW_HANDLE is None:
        _DRAW_HANDLE = bpy.types.SpaceView3D.draw_handler_add(_draw, (), "WINDOW", "POST_VIEW")


def _unregister(presenter):
    global _DRAW_HANDLE
    if presenter in _PRESENTERS:
        _PRESENTERS.remove(presenter)
    if not _PRESENTERS and _DRAW_HANDLE is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_DRAW_HANDLE, "WINDOW")
        _DRAW_HANDLE = None


# Meshes simulated or generated by Blender itself stay Blender objects.
_SIMULATED_MODIFIERS = frozenset({
    "CLOTH",
    "SOFT_BODY",
    "FLUID",
    "DYNAMIC_PAINT",
    "PARTICLE_SYSTEM",
    "MESH_CACHE",
    "MESH_SEQUENCE_CACHE",
    "NODES",
})


def presentable_meshes(root, armature, view_layer):
    """Visible model meshes that the model armature deforms and nothing else simulates."""
    model = None
    for name in ("bl_ext.blender_org.mmd_tools.core.model", "mmd_tools.core.model"):
        model = import_optional_module(name)
        if model is not None:
            break
    if model is None:
        return []
    return [
        obj
        for obj in model.FnModel.iterate_mesh_objects(root)
        if obj.type == "MESH"
        and obj.name in view_layer.objects
        and obj.visible_get()
        and any(
            modifier.type == "ARMATURE" and modifier.object == armature and modifier.show_viewport
            for modifier in obj.modifiers
        )
        and not any(modifier.type in _SIMULATED_MODIFIERS for modifier in obj.modifiers)
    ]


def invisible_dependents(armature, drawn):
    """Meshes nobody sees that Blender would still re-evaluate on every pose edit."""
    drawn = set(drawn)
    candidates = [
        obj
        for obj in bpy.context.view_layer.objects
        if obj.type == "MESH" and obj not in drawn
    ]
    dependent = {armature, *drawn}
    grew = True
    while grew:
        grew = False
        for obj in candidates:
            if obj in dependent:
                continue
            if obj.parent in dependent or any(
                getattr(modifier, "object", None) in dependent
                or getattr(modifier, "target", None) in dependent
                for modifier in obj.modifiers
            ):
                dependent.add(obj)
                grew = True
    return [
        obj
        for obj in candidates
        if obj in dependent and not obj.hide_viewport and not obj.visible_get()
    ]
