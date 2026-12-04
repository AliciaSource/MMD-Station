"""Fast display: the model is skinned and drawn by the add-on on the GPU.

Blender neither evaluates the armature nor deforms the meshes per tick; the
runtime hands over the solved pose and this module uploads one bone-matrix
texture per frame.  Shading follows the MMD material values, not Blender's
material nodes.
"""

import bpy
import gpu
import numpy as np

from ..blender_compat import import_optional_module
from . import pose_math


_BONES_PER_ROW = 256
_PRESENTERS = []
_DRAW_HANDLE = None
_SHADERS = {}

_VERTEX_SOURCE = """
mat4 boneMatrix(float value)
{
  int index = int(value + 0.5);
  ivec2 texel = ivec2((index % 256) * 4, index / 256);
  return mat4(texelFetch(boneTex, texel, 0),
              texelFetch(boneTex, texel + ivec2(1, 0), 0),
              texelFetch(boneTex, texel + ivec2(2, 0), 0),
              texelFetch(boneTex, texel + ivec2(3, 0), 0));
}

void main()
{
  mat4 skin = boneMatrix(bidx0.x) * bwgt0.x + boneMatrix(bidx0.y) * bwgt0.y
            + boneMatrix(bidx0.z) * bwgt0.z + boneMatrix(bidx0.w) * bwgt0.w;
  float total = bwgt0.x + bwgt0.y + bwgt0.z + bwgt0.w;
#ifdef WIDE_SKIN
  skin += boneMatrix(bidx1.x) * bwgt1.x + boneMatrix(bidx1.y) * bwgt1.y
        + boneMatrix(bidx1.z) * bwgt1.z + boneMatrix(bidx1.w) * bwgt1.w;
  total += bwgt1.x + bwgt1.y + bwgt1.z + bwgt1.w;
#endif
  vec4 position = vec4(pos, 1.0);
  vec3 normal = nrm;
  if (total > 0.0) {
    position = skin * position;
    normal = mat3(skin) * normal;
  }
  worldNormal = mat3(modelMatrix) * normal;
  texCoord = uv;
  gl_Position = viewProjection * (modelMatrix * position);
}
"""

_FRAGMENT_SOURCE = """
vec3 displayFromLinear(vec3 color)
{
  vec3 low = color * 12.92;
  vec3 high = 1.055 * pow(max(color, vec3(0.0)), vec3(1.0 / 2.4)) - 0.055;
  return mix(low, high, step(vec3(0.0031308), color));
}

vec3 linearFromDisplay(vec3 color)
{
  vec3 low = color / 12.92;
  vec3 high = pow((max(color, vec3(0.0)) + 0.055) / 1.055, vec3(2.4));
  return mix(low, high, step(vec3(0.04045), color));
}

void main()
{
  vec4 base = vec4(1.0);
  if (useTexture > 0.5) {
    base = texture(baseTex, texCoord);
    base.rgb = displayFromLinear(base.rgb);
  }
  float alpha = base.a * diffuse.a;
  if (alpha < 0.004) {
    discard;
  }
  vec3 normal = normalize(worldNormal);
  if (!gl_FrontFacing) {
    normal = -normal;
  }
  /* MMD: saturate(diffuse * light ambient + ambient), then a toon step. */
  vec3 lit = clamp(diffuse.rgb * 0.6 + ambient.rgb, 0.0, 1.0);
  float facing = dot(normal, lightDirection.xyz) * 0.5 + 0.5;
  float toon = mix(0.78, 1.0, smoothstep(0.42, 0.58, facing));
  /* The viewport overlay target is sRGB encoded, so it takes linear values. */
  fragColor = vec4(linearFromDisplay(base.rgb * lit * toon), alpha);
}
"""


def _shader(wide):
    shader = _SHADERS.get(wide)
    if shader is not None:
        return shader
    info = gpu.types.GPUShaderCreateInfo()
    if wide:
        info.define("WIDE_SKIN", "1")
    info.push_constant("MAT4", "viewProjection")
    info.push_constant("MAT4", "modelMatrix")
    info.push_constant("VEC4", "diffuse")
    info.push_constant("VEC4", "ambient")
    info.push_constant("VEC4", "lightDirection")
    info.push_constant("FLOAT", "useTexture")
    info.sampler(0, "FLOAT_2D", "boneTex")
    info.sampler(1, "FLOAT_2D", "baseTex")
    info.vertex_in(0, "VEC3", "pos")
    info.vertex_in(1, "VEC3", "nrm")
    info.vertex_in(2, "VEC2", "uv")
    info.vertex_in(3, "VEC4", "bidx0")
    info.vertex_in(4, "VEC4", "bwgt0")
    if wide:
        info.vertex_in(5, "VEC4", "bidx1")
        info.vertex_in(6, "VEC4", "bwgt1")
    interface = gpu.types.GPUStageInterfaceInfo("mmd_station_fast_iface")
    interface.smooth("VEC3", "worldNormal")
    interface.smooth("VEC2", "texCoord")
    info.vertex_out(interface)
    info.fragment_out(0, "VEC4", "fragColor")
    info.vertex_source(_VERTEX_SOURCE)
    info.fragment_source(_FRAGMENT_SOURCE)
    shader = gpu.shader.create_from_info(info)
    _SHADERS[wide] = shader
    return shader


def _base_texture_image(material):
    tree = material.node_tree if material is not None else None
    if tree is None:
        return None
    node = tree.nodes.get("mmd_base_tex")
    if node is not None and getattr(node, "image", None) is not None:
        return node.image
    for node in tree.nodes:
        if node.type == "TEX_IMAGE" and node.image is not None:
            return node.image
    return None


def _material_values(material):
    if material is None:
        return (0.8, 0.8, 0.8, 1.0), (0.2, 0.2, 0.2, 0.0), False
    mmd = getattr(material, "mmd_material", None)
    if mmd is not None:
        diffuse = (*tuple(mmd.diffuse_color)[:3], float(mmd.alpha))
        ambient = (*tuple(mmd.ambient_color)[:3], 0.0)
        return diffuse, ambient, bool(mmd.is_double_sided)
    color = tuple(material.diffuse_color)
    return color, (0.2, 0.2, 0.2, 0.0), not material.use_backface_culling


def _shape_mixed_positions(mesh):
    """Vertex positions with the current shape key values applied (no modifiers)."""
    count = len(mesh.vertices)
    positions = np.empty(count * 3, dtype=np.float32)
    keys = mesh.shape_keys
    if keys is None or not keys.use_relative:
        mesh.vertices.foreach_get("co", positions)
        return positions.reshape(-1, 3)
    reference = keys.reference_key
    reference.data.foreach_get("co", positions)
    result = positions.astype(np.float64)
    cache = {reference.name: positions.copy()}

    def coordinates(block):
        stored = cache.get(block.name)
        if stored is None:
            stored = np.empty(count * 3, dtype=np.float32)
            block.data.foreach_get("co", stored)
            cache[block.name] = stored
        return stored

    for block in keys.key_blocks:
        if block == reference or block.mute or abs(block.value) < 1.0e-6:
            continue
        result += float(block.value) * (
            coordinates(block).astype(np.float64)
            - coordinates(block.relative_key).astype(np.float64)
        )
    return result.astype(np.float32).reshape(-1, 3)


def shape_signature(meshes):
    return tuple(
        (obj.name, tuple(round(block.value, 6) for block in obj.data.shape_keys.key_blocks))
        for obj in meshes
        if obj.type == "MESH" and obj.data.shape_keys is not None
    )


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


def _invisible_dependents(armature, drawn):
    """Meshes nobody sees that Blender would still re-evaluate on every pose edit."""
    view_layer = bpy.context.view_layer
    drawn = set(drawn)
    candidates = [
        obj for obj in view_layer.objects if obj.type == "MESH" and obj not in drawn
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


class FastPresenter:
    """GPU copy of one model, fed with solved armature-space pose matrices."""

    def __init__(self, session, meshes, materials_in_order):
        self.root_name = session.root_name
        self.armature_name = session.armature_name
        self.layout = session.pose_layout
        self.rest_inverse = np.linalg.inv(self.layout.rest)
        self.texture = None
        self.batches = ()
        self.hidden = []
        self.mesh_names = tuple(obj.name for obj in meshes)
        self.signature = None
        self.truncated_vertices = 0
        self._live = None
        self._build(session.armature, meshes, materials_in_order)
        self.submit(self.layout.rest.copy())
        for obj in (*meshes, *_invisible_dependents(session.armature, meshes)):
            self.hidden.append((obj.name, bool(obj.hide_viewport)))
            obj.hide_viewport = True
        _register(self)

    def _build(self, armature, meshes, materials_in_order):
        bone_index = self.layout.index
        to_armature = np.array(armature.matrix_world.inverted_safe(), dtype=np.float64)
        prepared = []
        most = 0
        for obj in meshes:
            indices, weights, count = _vertex_influences(obj, bone_index, 8)
            most = max(most, count)
            prepared.append((obj, indices, weights))
        self.wide = most > 4
        streams = {name: [] for name in ("pos", "nrm", "uv", "bidx0", "bwgt0", "bidx1", "bwgt1")}
        triangles = {}
        self._position_slices = []
        offset = 0
        for obj, indices, weights in prepared:
            mesh = obj.data
            corners = len(mesh.loops)
            corner_vertex = np.empty(corners, dtype=np.int32)
            mesh.loops.foreach_get("vertex_index", corner_vertex)
            matrix = to_armature @ np.array(obj.matrix_world, dtype=np.float64)
            normals = np.empty(corners * 3, dtype=np.float32)
            mesh.corner_normals.foreach_get("vector", normals)
            rotation = matrix[:3, :3] / np.linalg.norm(matrix[:3, :3], axis=0)
            normals = (normals.reshape(-1, 3).astype(np.float64) @ rotation.T).astype(np.float32)
            uv = np.zeros(corners * 2, dtype=np.float32)
            layer = mesh.uv_layers[0] if len(mesh.uv_layers) else None
            if layer is not None:
                layer.data.foreach_get("uv", uv)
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
            unique_vertex = corner_vertex[first]
            count = len(first)
            streams["pos"].append(np.zeros((count, 3), dtype=np.float32))
            streams["nrm"].append(normals[first])
            streams["uv"].append(uv[first])
            streams["bidx0"].append(indices[unique_vertex, :4])
            streams["bwgt0"].append(weights[unique_vertex, :4])
            streams["bidx1"].append(indices[unique_vertex, 4:])
            streams["bwgt1"].append(weights[unique_vertex, 4:])
            self._position_slices.append(
                (obj.name, slice(offset, offset + count), unique_vertex, matrix)
            )
            mesh.calc_loop_triangles()
            triangle_count = len(mesh.loop_triangles)
            loops = np.empty(triangle_count * 3, dtype=np.int32)
            slots = np.empty(triangle_count, dtype=np.int32)
            mesh.loop_triangles.foreach_get("loops", loops)
            mesh.loop_triangles.foreach_get("material_index", slots)
            loops = inverse.ravel()[loops].astype(np.int32).reshape(-1, 3) + offset
            for slot in np.unique(slots):
                material = mesh.materials[int(slot)] if int(slot) < len(mesh.materials) else None
                triangles.setdefault(material, []).append(loops[slots == slot])
            offset += count
        self.vertex_count = offset
        self._streams = {name: np.concatenate(values) if values else np.zeros((0, 1), np.float32)
                         for name, values in streams.items()}
        order = {material: index for index, material in enumerate(materials_in_order)}
        self._material_triangles = sorted(
            ((material, np.concatenate(parts)) for material, parts in triangles.items()),
            key=lambda item: order.get(item[0], len(order)),
        )
        self.refresh_positions(force=True)

    def refresh_positions(self, force=False):
        """Rebuild vertex positions when shape key values changed."""
        meshes = [bpy.data.objects.get(name) for name in self.mesh_names]
        meshes = [obj for obj in meshes if obj is not None]
        signature = shape_signature(meshes)
        if not force and signature == self.signature:
            return False
        self.signature = signature
        positions = self._streams["pos"]
        for name, corner_slice, corner_vertex, matrix in self._position_slices:
            obj = bpy.data.objects.get(name)
            if obj is None:
                continue
            local = _shape_mixed_positions(obj.data).astype(np.float64)
            positions[corner_slice] = (local @ matrix[:3, :3].T + matrix[:3, 3]).astype(np.float32)[corner_vertex]
        self._upload()
        return True

    def _upload(self):
        shader = _shader(self.wide)
        vertex_format = gpu.types.GPUVertFormat()
        names = ["pos", "nrm", "uv", "bidx0", "bwgt0"] + (["bidx1", "bwgt1"] if self.wide else [])
        for name in names:
            vertex_format.attr_add(
                id=name, comp_type="F32", len=self._streams[name].shape[1], fetch_mode="FLOAT"
            )
        buffer = gpu.types.GPUVertBuf(format=vertex_format, len=self.vertex_count)
        for name in names:
            buffer.attr_fill(id=name, data=np.ascontiguousarray(self._streams[name]))
        batches = []
        for material, indices in self._material_triangles:
            element = gpu.types.GPUIndexBuf(type="TRIS", seq=np.ascontiguousarray(indices, dtype=np.int32))
            batch = gpu.types.GPUBatch(type="TRIS", buf=buffer, elem=element)
            diffuse, ambient, double_sided = _material_values(material)
            image = _base_texture_image(material)
            texture = None
            if image is not None and image.size[0] > 0 and image.size[1] > 0:
                try:
                    texture = gpu.texture.from_image(image)
                except Exception:
                    texture = None
            batches.append((batch, diffuse, ambient, double_sided, texture))
        self.shader = shader
        self.batches = tuple(batches)

    def submit(self, pose):
        """``pose``: solved armature-space matrices, one row per pose bone."""
        skin = pose @ self.rest_inverse
        count = len(skin)
        rows = -(-count // _BONES_PER_ROW)
        data = np.zeros((rows * _BONES_PER_ROW, 16), dtype=np.float32)
        data[:count] = skin.transpose(0, 2, 1).reshape(count, 16)
        flat = data.ravel()
        self.texture = gpu.types.GPUTexture(
            (_BONES_PER_ROW * 4, rows),
            format="RGBA32F",
            data=gpu.types.Buffer("FLOAT", len(flat), flat),
        )

    def follow(self, resolver, driver_locals):
        """While a resolver is set, every draw takes the pose Blender has just
        evaluated and carries these physics results onto it, so the mesh is where the
        bones are drawn. Without one, the submitted pose is shown as it is."""
        self._live = None if resolver is None else (resolver, driver_locals)

    def draw(self, view_projection):
        armature = bpy.data.objects.get(self.armature_name)
        if armature is None or self.texture is None or not self.batches:
            return
        if self._live is not None:
            resolver, driver_locals = self._live
            pose = pose_math.read_pose_matrices(armature.pose.bones)
            if len(pose) == self.layout.count:
                self.submit(resolver.resolve_relative(pose, driver_locals))
        shader = self.shader
        shader.bind()
        shader.uniform_float("viewProjection", view_projection)
        shader.uniform_float("modelMatrix", armature.matrix_world)
        shader.uniform_float("lightDirection", (0.40825, -0.40825, 0.8165, 0.0))
        shader.uniform_sampler("boneTex", self.texture)
        fallback = self.texture
        for batch, diffuse, ambient, double_sided, texture in self.batches:
            gpu.state.face_culling_set("NONE" if double_sided else "BACK")
            shader.uniform_float("diffuse", diffuse)
            shader.uniform_float("ambient", ambient)
            shader.uniform_float("useTexture", 1.0 if texture is not None else 0.0)
            shader.uniform_sampler("baseTex", texture if texture is not None else fallback)
            batch.draw(shader)

    def close(self):
        _unregister(self)
        for name, hidden in self.hidden:
            obj = bpy.data.objects.get(name)
            if obj is not None:
                obj.hide_viewport = hidden
        self.hidden = []
        self.batches = ()
        self.texture = None


def _draw():
    if not _PRESENTERS:
        return
    region_data = getattr(bpy.context, "region_data", None)
    if region_data is None:
        return
    gpu.state.depth_test_set("LESS_EQUAL")
    gpu.state.depth_mask_set(True)
    gpu.state.blend_set("ALPHA")
    try:
        for presenter in tuple(_PRESENTERS):
            presenter.draw(region_data.perspective_matrix)
    finally:
        gpu.state.face_culling_set("NONE")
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


def close_all():
    for presenter in tuple(_PRESENTERS):
        presenter.close()
