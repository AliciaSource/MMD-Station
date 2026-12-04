from ..i18n import iface, report
import bpy
from bpy.props import (
    BoolProperty,
    EnumProperty,
    FloatVectorProperty,
    IntProperty,
    StringProperty,
)
from bpy.types import Operator

from .ffi import library_path
from .runtime import (
    _model_armature,
    active_session_info,
    align_model_physics_to_pose,
    fast_transport_clear_cache,
    fast_transport_info,
    fast_transport_pause,
    fast_transport_play,
    fast_transport_precache,
    fast_transport_stop,
    is_running,
    model_scale_info,
    preview_model_id,
    preview_roots,
    register_model_id_service,
    renumber_preview_models,
    reset_all_previews,
    reset_preview,
    set_runtime_suspended,
    start_preview,
    stop_preview,
)


_INTERACTION_GROUP_ITEMS = []


def _mark_scale_as_user_selected(root, _context):
    if not root.get("spx_mmd_scale_assignment"):
        root["spx_mmd_scale_user_selected"] = True


def _interaction_group_items(_root, context):
    scene = context.scene if context is not None else bpy.context.scene
    _INTERACTION_GROUP_ITEMS.clear()
    for root in preview_roots(scene):
        model_id = preview_model_id(root)
        if model_id is not None:
            _INTERACTION_GROUP_ITEMS.append(
                (
                    str(model_id),
                    f"#{model_id} {root.name}",
                    "选择相同编号且基础尺度相同的模型共享碰撞 world",
                )
            )
    return _INTERACTION_GROUP_ITEMS


class SPX_OT_StartMMDPhysicsPreview(Operator):
    bl_idname = "surface_proxy.start_mmd_physics_preview"
    bl_label = "开始物理预览"
    bl_description = "用独立 Rust DLL 读取当前 MMD 刚体和 Joint 并驱动骨骼"

    def execute(self, context):
        try:
            sessions = start_preview(context)
        except (RuntimeError, OSError, ValueError) as error:
            report(self, {"ERROR"}, str(error))
            return {"CANCELLED"}
        report(self,
            {"INFO"},
            f"Rust 物理预览已启动：{len(sessions)} 个模型，"
            f"{sum(session.dynamic_rigid_count for session in sessions)} 个动态刚体",
        )
        unanchored = [
            component
            for session in sessions
            for component in session.unanchored_dynamic_components
        ]
        if unanchored:
            examples = "、".join(
                component[0]
                for component in unanchored[:3]
            )
            report(self,
                {"WARNING"},
                f"发现 {len(unanchored)} 组未连接静态刚体的动态链，"
                f"将按 MMD 语义自由下落：{examples}",
            )
        return {"FINISHED"}


class SPX_OT_StopMMDPhysicsPreview(Operator):
    bl_idname = "surface_proxy.stop_mmd_physics_preview"
    bl_label = "停止并恢复姿态"

    root_name: StringProperty(options={"HIDDEN"})

    def execute(self, _context):
        root = bpy.data.objects.get(self.root_name) if self.root_name else None
        if root is None:
            root = _context.scene.surface_proxy_creator.mmd_root
        stop_preview(root=root, restore=True)
        return {"FINISHED"}


class SPX_OT_StopAllMMDPhysicsPreviews(Operator):
    bl_idname = "surface_proxy.stop_all_mmd_physics_previews"
    bl_label = "停止全部"

    def execute(self, _context):
        stop_preview(restore=True)
        return {"FINISHED"}


class SPX_OT_SetMMDPhysicsPreviewSelection(Operator):
    bl_idname = "surface_proxy.set_mmd_physics_preview_selection"
    bl_label = "设置模型选择"

    selected: BoolProperty(options={"HIDDEN"})

    def execute(self, context):
        for root in preview_roots(context.scene):
            root.spx_physics_preview_selected = self.selected
        return {"FINISHED"}


class SPX_OT_RenumberMMDPhysicsPreviewModels(Operator):
    bl_idname = "surface_proxy.renumber_mmd_physics_preview_models"
    bl_label = "重新排序编号"
    bl_description = "压缩模型编号空缺，同时保留现有模型交互组关系"

    def execute(self, context):
        try:
            roots = renumber_preview_models(context.scene)
        except RuntimeError as error:
            report(self, {"ERROR"}, str(error))
            return {"CANCELLED"}
        report(self, {"INFO"}, f"已重新排序 {len(roots)} 个 MMD 模型编号")
        return {"FINISHED"}


class SPX_OT_ResetMMDPhysicsPreview(Operator):
    bl_idname = "surface_proxy.reset_mmd_physics_preview"
    bl_label = "重置物理预览"

    root_name: StringProperty(options={"HIDDEN"})

    def execute(self, _context):
        try:
            root = bpy.data.objects.get(self.root_name) if self.root_name else None
            if root is None:
                root = _context.scene.surface_proxy_creator.mmd_root
            reset_preview(root)
        except (RuntimeError, OSError, ValueError) as error:
            report(self, {"ERROR"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}


class SPX_OT_ResetAllMMDPhysicsPreviews(Operator):
    bl_idname = "surface_proxy.reset_all_mmd_physics_previews"
    bl_label = "重置全部物理预览"

    def execute(self, _context):
        try:
            sessions = reset_all_previews()
        except (RuntimeError, OSError, ValueError) as error:
            report(self, {"ERROR"}, str(error))
            return {"CANCELLED"}
        report(self, {"INFO"}, f"已重置 {len(sessions)} 个模型的物理预览")
        return {"FINISHED"}


class SPX_OT_AlignMMDPhysicsToPose(Operator):
    bl_idname = "surface_proxy.align_mmd_physics_to_pose"
    bl_label = "更新刚体与 Joint 到当前姿态"
    bl_description = "根据 Rest Pose 到当前 Pose 的骨骼变换更新刚体和 Joint；物理烘焙结果会切回源 Action，并停用会覆盖矩阵的 Blender Rigid Body World"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        settings = context.scene.surface_proxy_creator
        if settings.preview_scope == "MODEL":
            roots = tuple(
                root
                for root in preview_roots(context.scene)
                if root.spx_physics_preview_selected
            )
        else:
            roots = (settings.mmd_root,) if settings.mmd_root is not None else ()
        if not roots:
            report(self, {"WARNING"}, "请先选择至少一个 MMD 模型")
            return {"CANCELLED"}
        if any(is_running(root) for root in roots):
            report(self, {"WARNING"}, "请先停止所选模型的物理预览")
            return {"CANCELLED"}
        generated_action_count = 0
        for root in roots:
            armature = _model_armature(root)
            action = (
                armature.animation_data.action
                if armature is not None and armature.animation_data is not None
                else None
            )
            if action is not None and action.get(
                "mmd_station_physics_generated",
                False,
            ):
                generated_action_count += 1
        rigid_body_world_was_enabled = bool(
            context.scene.rigidbody_world is not None
            and context.scene.rigidbody_world.enabled
        )
        try:
            counts = [align_model_physics_to_pose(root) for root in roots]
        except (RuntimeError, ValueError) as error:
            report(self, {"ERROR"}, str(error))
            return {"CANCELLED"}
        rigid_count = sum(item[0] for item in counts)
        joint_count = sum(item[1] for item in counts)
        source_note = (
            "，并已切回对应源 Action"
            if generated_action_count
            else ""
        )
        world_note = (
            "；已停用 Blender Rigid Body World，避免其覆盖更新结果"
            if rigid_body_world_was_enabled
            else ""
        )
        report(self,
            {"INFO"},
            f"已按当前姿态更新 {rigid_count} 个刚体和 {joint_count} 个 Joint{source_note}{world_note}",
        )
        return {"FINISHED"}


class SPX_OT_FastTransport(Operator):
    bl_idname = "surface_proxy.fast_transport"
    bl_label = "极速播放"
    bl_description = "由插件按缓存的动作姿态播放，不推进 Blender 时间线；首次经过的帧会先由 Blender 求值一次"

    action: EnumProperty(
        items=(
            ("PLAY", "播放", "从当前位置播放；到达末尾后再次播放会回到起点并重置物理"),
            ("PAUSE", "暂停", "暂停并把 Blender 时间线放到当前显示的帧"),
            ("STOP", "回到起点", "回到起始帧并按该帧姿态重置物理"),
            ("CLEAR", "清空缓存", "丢弃已缓存的动作姿态，下次播放时重新读取"),
        ),
        options={"HIDDEN"},
    )

    def execute(self, context):
        try:
            if self.action == "PLAY":
                fast_transport_play(context)
            elif self.action == "PAUSE":
                fast_transport_pause()
            elif self.action == "STOP":
                fast_transport_stop(context)
            else:
                fast_transport_clear_cache()
        except RuntimeError as error:
            report(self, {"ERROR"}, str(error))
            return {"CANCELLED"}
        return {"FINISHED"}


class SPX_OT_FastTransportPrecache(Operator):
    bl_idname = "surface_proxy.fast_transport_precache"
    bl_label = "预缓存动作"
    bl_description = "先把整段帧范围的动作姿态读入缓存，之后播放全程不再经过 Blender 求值；Esc 或右键取消"

    then_play: BoolProperty(options={"HIDDEN", "SKIP_SAVE"})

    def invoke(self, context, _event):
        info = fast_transport_info()
        if info is None:
            report(self, {"ERROR"}, "极速模式尚未启动")
            return {"CANCELLED"}
        fast_transport_pause()
        self._frame = context.scene.frame_current
        set_runtime_suspended(True)
        self._total = max(fast_transport_precache(context, budget_seconds=0.0), 1)
        window_manager = context.window_manager
        self._timer = window_manager.event_timer_add(0.01, window=context.window)
        window_manager.modal_handler_add(self)
        window_manager.progress_begin(0, self._total)
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        if event.type in {"ESC", "RIGHTMOUSE"}:
            return self._finish(context, {"CANCELLED"})
        if event.type != "TIMER":
            return {"RUNNING_MODAL"}
        remaining = fast_transport_precache(context)
        context.window_manager.progress_update(self._total - remaining)
        if remaining:
            return {"RUNNING_MODAL"}
        return self._finish(context, {"FINISHED"})

    def _finish(self, context, result):
        window_manager = context.window_manager
        window_manager.event_timer_remove(self._timer)
        window_manager.progress_end()
        context.scene.frame_set(self._frame)
        set_runtime_suspended(False)
        if self.then_play and result == {"FINISHED"}:
            fast_transport_play(context)
        return result


def register_settings(cls):
    bpy.types.Object.spx_physics_preview_selected = BoolProperty(
        name="参与物理预览",
        default=False,
        options={"SKIP_SAVE"},
    )
    bpy.types.Object.spx_mmd_import_scale_override = EnumProperty(
        name="求解尺度",
        items=(
            ("0.08", "0.08", "按 0.08 导入尺度求解"),
            ("0.1", "0.1", "按 0.1 导入尺度求解"),
        ),
        default="0.08",
        update=_mark_scale_as_user_selected,
    )
    bpy.types.Object.spx_mmd_interaction_group_id = EnumProperty(
        name="交互编号",
        description="相同求解尺度和相同编号的模型共享 Bullet world；停止对应模型的预览后可修改",
        items=_interaction_group_items,
    )
    annotations = cls.__annotations__
    annotations["preview_running"] = BoolProperty(
        name="正在预览",
        default=False,
        options={"HIDDEN", "SKIP_SAVE"},
    )
    annotations["preview_frequency"] = IntProperty(
        name="固定频率",
        description="Rust 求解器固定步长频率",
        default=60,
        min=30,
        max=240,
    )
    annotations["preview_status"] = StringProperty(
        name="预览状态",
        default="已停止",
        options={"HIDDEN", "SKIP_SAVE"},
    )
    annotations["preview_scope"] = EnumProperty(
        name="预览范围",
        description="当前代理只求解该代理，并保留模型的 0 型刚体作为锚点和碰撞体",
        items=(
            ("CURRENT_PROXY", "当前代理", "不释放模型中其它动态刚体"),
            ("MODEL", "整个模型", "求解模型中的全部刚体和 Joint"),
        ),
        default="CURRENT_PROXY",
    )
    annotations["preview_display_mode"] = EnumProperty(
        name="显示方式",
        description="预览结果的显示方式；切换前需停止全部物理预览",
        items=(
            (
                "BLENDER",
                "Blender 显示",
                "结果写回骨架，由 Blender 变形并用 Blender 材质显示；可与其它物理体系共存，帧率取决于模型在 Blender 中的求值量",
            ),
            (
                "FAST",
                "极速模式",
                "由插件在 GPU 上直接蒙皮并按 MMD 材质绘制，不经过 Blender 的骨架与网格求值；用于以高帧率核对物理是否正确",
            ),
        ),
        default="BLENDER",
    )
    annotations["preview_pose_source"] = EnumProperty(
        name="姿态来源",
        description="物理从哪里读取骨骼姿态；切换前需停止全部物理预览",
        items=(
            (
                "BLENDER",
                "Blender 求值",
                "读取 Blender 对动作、约束和驱动器求值后的骨骼姿态；可与其它插件和其它物理体系共存",
            ),
            (
                "MMD",
                "MMD 原生求值",
                "由原生求值器直接读取源 PMX 与 VMD，按 MikuMikuDance 的方式每 1/60 秒求一次姿态并交给物理；用于与 MikuMikuDance 核对，不读取 Blender 里对骨骼的改动",
            ),
        ),
        default="BLENDER",
    )
    annotations["preview_solver_target"] = EnumProperty(
        name="物理 DLL",
        description="选择预览 DLL 的目标实现；切换前需停止全部物理预览",
        items=(
            ("MMD", "MMD 本体", "按 MikuMikuDance 9.32 x64 构建的 DLL；解算核心已用其播放轨迹逐位验证"),
            ("PMX", "PMX Editor", "按 PMX Editor 0.2.5.4 的物理库构建的 DLL；解算核心已用其逐步结果逐位验证"),
        ),
        default="MMD",
    )
    annotations["preview_pmx_drive"] = EnumProperty(
        name="驱动方式",
        description="PMX Editor 物理 DLL 按谁的方式建立世界和推进；切换前需停止全部物理预览",
        items=(
            (
                "STATION",
                "MMD Station",
                "刚体按预览开始时所在的位置绑定骨骼，跟骨刚体的目标在子步之间插值；与此前版本一致",
            ),
            (
                "EDITOR",
                "PMX Editor 动作视图",
                "按此刻导出的 PMX 的数值与顺序建立刚体和 Joint，刚体绑定骨骼的静置姿态；复位、每帧步数、拉回跑远的刚体都照 PMX Editor 0.2.5.4 的动作视图执行，用于与 PMX Editor 核对",
            ),
        ),
        default="STATION",
    )
    annotations["preview_substeps"] = IntProperty(
        name="最大追帧步数",
        description="对应 MMD/Bullet 的 maxSubSteps；物理固定为 60 Hz，正常 60 FPS 下该值不会改变弹簧响应",
        default=10,
        min=1,
        max=32,
    )
    annotations["preview_gravity"] = FloatVectorProperty(
        name="重力",
        size=3,
        subtype="ACCELERATION",
        description="MMD 重力参数；DLL 内部独立处理模型几何尺度，不需要按 0.08 导入比例换算",
        default=(0.0, 0.0, -9.8),
    )
    annotations["preview_update_rigids"] = BoolProperty(
        name="显示刚体运动",
        description="每个物理解算 tick 同步 MMD 刚体和 Joint 调试对象；关闭可省去对象回写成本",
        default=True,
    )
    register_model_id_service()


_DISPLAY_HINTS = {
    "BLENDER": ("写回骨架，用 Blender 材质显示", "MATERIAL"),
    "FAST": ("插件直绘 MMD 材质，仅用于核对物理", "SHADING_RENDERED"),
}


def _draw_model_list(box):
    roots = preview_roots(bpy.context.scene)
    header = box.row(align=True)
    header.label(text="参与预览的 MMD 模型")
    select_all = header.operator(SPX_OT_SetMMDPhysicsPreviewSelection.bl_idname, text="全选")
    select_all.selected = True
    select_none = header.operator(SPX_OT_SetMMDPhysicsPreviewSelection.bl_idname, text="全不选")
    select_none.selected = False
    renumber = header.row(align=True)
    renumber.enabled = not is_running()
    renumber.operator(
        SPX_OT_RenumberMMDPhysicsPreviewModels.bl_idname,
        text="重新排序编号",
        icon="SORT_ASC",
    )
    for root in roots:
        try:
            model_row = box.row(align=True)
            model_id = preview_model_id(root)
            label = f"#{model_id} {root.name}" if model_id is not None else root.name
            model_row.prop(root, "spx_physics_preview_selected", text=iface(label))
            model_row.prop(root, "spx_mmd_import_scale_override", text="求解尺度")
            import_scale, world_scale, overridden = model_scale_info(root)
            scale_kind = "自定义" if overridden else "原生"
            model_row.label(text=iface(f"{scale_kind} {import_scale:g} / DLL ×{world_scale:g}"))
            group_row = model_row.row(align=True)
            group_row.enabled = not is_running(root)
            group_row.prop(root, "spx_mmd_interaction_group_id", text="交互编号")
        except RuntimeError:
            model_row.label(text="无法自动识别；请选择 0.08 或 0.1", icon="ERROR")
        except Exception:
            error_row = box.row(align=True)
            error_row.label(text=iface(f"{root.name} 的预览设置无效"), icon="ERROR")


def _draw_transport(box, settings, running):
    row = box.row(align=True)
    row.scale_y = 1.3
    start = row.row(align=True)
    if settings.preview_scope == "MODEL":
        selected_roots = tuple(
            root
            for root in preview_roots(bpy.context.scene)
            if root.spx_physics_preview_selected
        )
        start.enabled = any(not is_running(root) for root in selected_roots)
        start.operator(
            SPX_OT_StartMMDPhysicsPreview.bl_idname,
            text="启动已勾选模型",
            icon="PLAY",
        )
        stop_all = row.row(align=True)
        stop_all.enabled = is_running()
        stop_all.operator(
            SPX_OT_StopAllMMDPhysicsPreviews.bl_idname,
            text="停止全部",
            icon="CANCEL",
        )
        reset_all = row.row(align=True)
        reset_all.enabled = is_running()
        reset_all.operator(
            SPX_OT_ResetAllMMDPhysicsPreviews.bl_idname,
            text="重置全部",
            icon="FILE_REFRESH",
        )
        return
    start.enabled = not running
    start.operator(
        SPX_OT_StartMMDPhysicsPreview.bl_idname,
        text="启动当前代理",
        icon="PLAY",
    )
    stop = row.row(align=True)
    stop.enabled = running
    stop.operator(
        SPX_OT_StopMMDPhysicsPreview.bl_idname,
        text="停止当前模型",
        icon="PAUSE",
    )
    reset = row.row(align=True)
    reset.enabled = running
    reset.operator(SPX_OT_ResetMMDPhysicsPreview.bl_idname, icon="FILE_REFRESH")


def _draw_fast_transport(box, info):
    column = box.column(align=True)
    row = column.row(align=True)
    if info["playing"]:
        row.operator(SPX_OT_FastTransport.bl_idname, text="暂停", icon="PAUSE").action = "PAUSE"
    elif info["cached"] < info["total"]:
        # Missing frames are read first, so the whole run comes from the cache.
        row.operator(
            SPX_OT_FastTransportPrecache.bl_idname,
            text="播放动作",
            icon="PLAY",
        ).then_play = True
    else:
        row.operator(SPX_OT_FastTransport.bl_idname, text="播放动作", icon="PLAY").action = "PLAY"
    row.operator(SPX_OT_FastTransport.bl_idname, text="回到起点", icon="REW").action = "STOP"
    cache_row = column.row(align=True)
    cache_row.enabled = not info["playing"]
    cache_row.operator(
        SPX_OT_FastTransportPrecache.bl_idname,
        text="预缓存动作",
        icon="IMPORT",
    ).then_play = False
    cache_row.operator(SPX_OT_FastTransport.bl_idname, text="清空缓存", icon="TRASH").action = "CLEAR"
    frame = int(round(info["frame"])) if info["positioned"] else info["start"]
    column.label(
        text=iface(
            f"帧 {frame} / {info['start']}–{info['end']}"
            + f"  已缓存 {info['cached']} / {info['total']}"
        ),
        icon="TIME",
    )


def _draw_sessions(box, sessions):
    active_box = box.box()
    active_box.label(text="正在预览的模型", icon="OUTLINER_OB_ARMATURE")
    for root_name, import_scale, world_scale, interaction_group, solver_target in sessions:
        session_row = active_box.row(align=True)
        session_row.label(
            text=(
                iface(f"{root_name}  导入 {import_scale:g} / DLL ×{world_scale:g}"
                + f" / {solver_target} / 交互编号 #{interaction_group}")
            )
        )
        reset_operator = session_row.operator(
            SPX_OT_ResetMMDPhysicsPreview.bl_idname,
            text="",
            icon="FILE_REFRESH",
        )
        reset_operator.root_name = root_name
        operator = session_row.operator(
            SPX_OT_StopMMDPhysicsPreview.bl_idname,
            text="",
            icon="X",
        )
        operator.root_name = root_name


def draw_preview(layout, settings):
    from .bake import active_progress, draw_bake

    sessions = active_session_info()
    running_any = is_running()
    running = (
        is_running(settings.mmd_root)
        if settings.preview_scope == "CURRENT_PROXY"
        else any(
            is_running(root)
            for root in preview_roots(bpy.context.scene)
            if root.spx_physics_preview_selected
        )
    )
    box = layout.box()
    title = box.row(align=True)
    title.label(text="Rust MMD 物理预览", icon="PHYSICS")
    title.label(text=iface(settings.preview_status), icon="PLAY" if sessions else "PAUSE")

    box.prop(settings, "preview_scope", expand=True)
    if settings.preview_scope == "CURRENT_PROXY":
        box.prop(settings, "mmd_root")
        box.prop(settings, "physics_proxy", text="当前代理")
    else:
        _draw_model_list(box)

    display = box.column(align=True)
    mode_row = display.row(align=True)
    mode_row.enabled = not running_any
    mode_row.prop(settings, "preview_display_mode", expand=True)
    hint, icon = _DISPLAY_HINTS[settings.preview_display_mode]
    display.label(text=iface(hint), icon=icon)
    if settings.preview_display_mode == "FAST":
        display.label(text="拖骨骼或播放动作时帧率受 Blender 限制", icon="INFO")
    _draw_transport(box, settings, running)
    fast = fast_transport_info()
    if fast is not None:
        _draw_fast_transport(box, fast)
    if sessions:
        _draw_sessions(box, sessions)

    header, body = box.panel("mmd_station_physics_solver", default_closed=True)
    header.label(text="解算设置", icon="PREFERENCES")
    if body is not None:
        target_row = body.row()
        target_row.enabled = not running_any
        target_row.prop(settings, "preview_solver_target")
        if not library_path(settings.preview_solver_target).is_file():
            body.label(
                text=iface(f"{settings.preview_solver_target} DLL 缺失"),
                icon="ERROR",
            )
        source_row = body.row()
        source_row.enabled = not running_any and settings.preview_solver_target == "MMD"
        source_row.prop(settings, "preview_pose_source")
        if settings.preview_pose_source == "MMD":
            body.label(text="物理只读取源 PMX 与 VMD，不读取 Blender 里对骨骼的改动", icon="INFO")
        drive_row = body.row()
        drive_row.enabled = not running_any and settings.preview_solver_target == "PMX"
        drive_row.prop(settings, "preview_pmx_drive")
        if settings.preview_solver_target == "PMX" and settings.preview_pmx_drive == "EDITOR":
            body.label(text="PMX Editor 的默认重力是 9.81，本面板默认 9.8", icon="INFO")
        row = body.row(align=True)
        row.prop(settings, "preview_frequency")
        row.prop(settings, "preview_substeps")
        body.prop(settings, "preview_gravity")
        rigid_row = body.row()
        rigid_row.enabled = settings.preview_display_mode != "FAST"
        rigid_row.prop(settings, "preview_update_rigids")

    header, body = box.panel("mmd_station_physics_tools", default_closed=True)
    header.label(text="刚体工具", icon="CONSTRAINT")
    if body is not None:
        align_row = body.row()
        align_row.enabled = not running_any and active_progress() is None
        align_row.operator(
            SPX_OT_AlignMMDPhysicsToPose.bl_idname,
            text="更新刚体 / Joint 到当前姿态",
            icon="CONSTRAINT",
        )
        body.label(text="按 Rest Pose 变换并保留刚体、Joint 的原始偏移", icon="INFO")

    header, body = box.panel("mmd_station_physics_notes", default_closed=True)
    header.label(text="说明", icon="INFO")
    if body is not None:
        notes = body.column(align=True)
        notes.label(text="默认各模型按自己的编号独立并行；同求解尺度、同编号共享碰撞 world")
        notes.label(text="强制修改求解尺度会改变 MMD 空间尺寸，并失去原尺寸 bit 级对齐")
        notes.label(text="清空全部姿态或发生异常时恢复启动快照并继续运行")
        notes.label(text="启动快照包含全部骨骼、刚体和 Joint")
        notes.label(text="不创建 Blender Rigid Body World")

    draw_bake(layout, settings)


CLASSES = (
    SPX_OT_FastTransport,
    SPX_OT_FastTransportPrecache,
    SPX_OT_StartMMDPhysicsPreview,
    SPX_OT_StopMMDPhysicsPreview,
    SPX_OT_StopAllMMDPhysicsPreviews,
    SPX_OT_SetMMDPhysicsPreviewSelection,
    SPX_OT_RenumberMMDPhysicsPreviewModels,
    SPX_OT_ResetMMDPhysicsPreview,
    SPX_OT_ResetAllMMDPhysicsPreviews,
    SPX_OT_AlignMMDPhysicsToPose,
)
