"""What the fast display changes in the scene while it runs, and taking it back.

The meshes it draws itself and the model's rigid bodies and joints are hidden from
Blender, and mmd_tools' Bone Morph drivers are muted while nothing they read changes:
binding the morph sliders puts several drivers on the armature for every bone of every
Bone Morph, and Blender runs all of them again on every frame and on every change of a
pose, about a tenth of a second for a model with a thousand of them.

A saved file holds none of this. Undo steps made while the preview runs do, so everything
changed carries a mark, by which it is put back when such a step is returned to later.
"""

import re

import bpy
import numpy as np
from bpy.app.handlers import persistent


HIDDEN_KEY = "mmd_station_fast_hidden"
MUTED_KEY = "mmd_station_fast_muted"
_BINDING = 'constraints["mmd_bind'
_KEY_VALUE = re.compile(r'data\.shape_keys\.key_blocks\["(.+)"\]\.value$')
_ACTIVE = []


def _hide(obj):
    if HIDDEN_KEY not in obj:
        obj[HIDDEN_KEY] = bool(obj.hide_viewport)
    if not obj.hide_viewport:
        obj.hide_viewport = True


def _reveal(obj):
    if HIDDEN_KEY in obj:
        obj.hide_viewport = bool(obj[HIDDEN_KEY])
        del obj[HIDDEN_KEY]


def _set_mutes(armature, indices, muted):
    drivers = armature.animation_data.drivers
    flags = np.empty(len(drivers), dtype=bool)
    drivers.foreach_get("mute", flags)
    flags[indices] = muted
    drivers.foreach_set("mute", flags)
    armature.update_tag()


def _mute(armature, indices):
    if len(indices) and MUTED_KEY not in armature:
        armature[MUTED_KEY] = [int(index) for index in indices]
        _set_mutes(armature, indices, True)


def _unmute(armature):
    if MUTED_KEY not in armature:
        return
    indices = np.array(armature[MUTED_KEY], dtype=np.int64)
    del armature[MUTED_KEY]
    if armature.animation_data is not None:
        _set_mutes(armature, indices[indices < len(armature.animation_data.drivers)], False)


class MorphDrivers:
    """The binding drivers of an armature and what they read."""

    def __init__(self, armature):
        animation = armature.animation_data
        drivers = animation.drivers if animation is not None else ()
        self.count = len(drivers)
        sources = {}
        self.reads = {}
        for index, curve in enumerate(drivers):
            if _BINDING not in curve.data_path or curve.mute:
                continue
            targets = [variable.targets[0] for variable in curve.driver.variables]
            if any(target.id is None for target in targets):
                continue
            self.reads[index] = {
                sources.setdefault((target.id.name, target.data_path), len(sources))
                for target in targets
            }
        # The values of shape keys are read a whole datablock at a time.
        blocks = {}
        self.paths = []
        for (name, path), slot in sources.items():
            match = _KEY_VALUE.match(path)
            if match is None:
                self.paths.append((slot, name, path))
                continue
            keys = bpy.data.objects[name].data.shape_keys.key_blocks
            slots, rows = blocks.setdefault(name, ([], []))
            slots.append(slot)
            rows.append(keys.find(bpy.utils.unescape_identifier(match[1])))
        self.blocks = tuple((name, slots, rows) for name, (slots, rows) in blocks.items())
        self.values = np.zeros(len(sources), dtype=np.float64)
        self.values = self.read()

    def read(self):
        values = self.values.copy()
        for name, slots, rows in self.blocks:
            keys = bpy.data.objects[name].data.shape_keys.key_blocks
            block_values = np.empty(len(keys), dtype=np.float32)
            keys.foreach_get("value", block_values)
            values[slots] = block_values[rows]
        for slot, name, path in self.paths:
            values[slot] = float(bpy.data.objects[name].path_resolve(path))
        return values

    def take_moved(self):
        """The drivers that have to run: what they read is not what it was. They stay
        with Blender from then on."""
        values = self.read()
        changed = set(np.flatnonzero(values != self.values).tolist())
        self.values = values
        moved = [index for index, slots in self.reads.items() if slots & changed]
        for index in moved:
            del self.reads[index]
        return moved


class FastScene:
    def __init__(self, armature, hidden):
        self.armature_name = armature.name
        self.hidden_names = tuple(obj.name for obj in hidden)
        self.drivers = MorphDrivers(armature)
        self.apply()
        _ACTIVE.append(self)
        for handlers, handler in _HANDLERS:
            if handler not in handlers:
                handlers.append(handler)

    def apply(self):
        for name in self.hidden_names:
            obj = bpy.data.objects.get(name)
            if obj is not None:
                _hide(obj)
        armature = bpy.data.objects.get(self.armature_name)
        if armature is not None:
            _mute(armature, list(self.drivers.reads))

    def revert(self):
        for name in self.hidden_names:
            obj = bpy.data.objects.get(name)
            if obj is not None:
                _reveal(obj)
        armature = bpy.data.objects.get(self.armature_name)
        if armature is not None:
            _unmute(armature)

    def follow_morphs(self):
        """Give the drivers whose morphs moved back to Blender. Returns whether the
        armature has to be evaluated again for it."""
        armature = bpy.data.objects.get(self.armature_name)
        if armature is None or not self.drivers.count:
            return False
        if len(armature.animation_data.drivers) != self.drivers.count:
            # Bound again: other drivers, none of them muted.
            if MUTED_KEY in armature:
                del armature[MUTED_KEY]
            self.drivers = MorphDrivers(armature)
            _mute(armature, list(self.drivers.reads))
            return False
        moved = self.drivers.take_moved()
        if not moved:
            return False
        _unmute(armature)
        _mute(armature, list(self.drivers.reads))
        return True

    def close(self):
        _ACTIVE.remove(self)
        for handlers, handler in _HANDLERS:
            if not _ACTIVE and handler in handlers:
                handlers.remove(handler)
        self.revert()


@persistent
def _follow_morphs(_scene, _depsgraph=None):
    if any([scene.follow_morphs() for scene in _ACTIVE]):
        bpy.context.view_layer.update()


@persistent
def _before_save(_filepath):
    for scene in _ACTIVE:
        scene.revert()


@persistent
def _after_save(_filepath):
    for scene in _ACTIVE:
        scene.apply()


_HANDLERS = (
    (bpy.app.handlers.frame_change_post, _follow_morphs),
    (bpy.app.handlers.depsgraph_update_post, _follow_morphs),
    (bpy.app.handlers.save_pre, _before_save),
    (bpy.app.handlers.save_post, _after_save),
    (bpy.app.handlers.save_post_fail, _after_save),
)


@persistent
def _put_back(_scene):
    """After undo, redo or loading a file: what a running fast display left there."""
    for scene in _ACTIVE:
        # The step may hold other drivers muted than the ones that are still now.
        scene.revert()
        scene.apply()
        scene.drivers.values = scene.drivers.read()
    hidden = {name for scene in _ACTIVE for name in scene.hidden_names}
    armatures = {scene.armature_name for scene in _ACTIVE}
    for obj in bpy.data.objects:
        if obj.name not in hidden:
            _reveal(obj)
        if obj.name not in armatures:
            _unmute(obj)


_SERVICE = (
    bpy.app.handlers.undo_post,
    bpy.app.handlers.redo_post,
    bpy.app.handlers.load_post,
)


def register_service():
    for handlers in _SERVICE:
        if _put_back not in handlers:
            handlers.append(_put_back)


def unregister_service():
    for handlers in _SERVICE:
        if _put_back in handlers:
            handlers.remove(_put_back)
