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
    is_running,
    model_scale_info,
    preview_model_id,
    preview_roots,
    register_model_id_service,
    renumber_preview_models,
    reset_all_previews,
    reset_preview,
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
    bl_description = "按骨骼从静置姿态到当前姿态的变换，把刚体和 Joint 对象摆到当前姿态处，便于查看和编辑；物理预览与烘焙不需要先执行它，执行过也不影响结果。物理烘焙结果会切回源 Action，并停用会覆盖矩阵的 Blender Rigid Body World"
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


def _redraw_views(_settings, context):
    for window in context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()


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
                "由插件在 GPU 上蒙皮并画成素模，不显示贴图和材质；摆姿势和播放都比 Blender 显示流畅，用于核对物理效果",
            ),
        ),
        default="BLENDER",
    )
    annotations["preview_fast_content"] = EnumProperty(
        name="显示内容",
        description="极速模式画什么；运行中可随时切换",
        items=(
            ("MESH", "网格", "只画模型网格"),
            ("BOTH", "网格 + 刚体", "在网格上叠加刚体线框；被网格挡住的部分变淡"),
            ("RIGIDS", "刚体", "只画刚体线框"),
        ),
        default="MESH",
        update=_redraw_views,
    )
    annotations["preview_fast_tint"] = BoolProperty(
        name="标出物理部位",
        description="把受物理骨骼影响的部位染成淡蓝色，按权重过渡",
        default=True,
        update=_redraw_views,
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
            (
                "PMX",
                "PMX Editor",
                "按 PMX Editor 0.2.5.4 的物理库构建的 DLL，并照它的动作视图驱动：刚体与 Joint 取此刻导出的 PMX 的数值，刚体绑定骨骼的静置姿态；同样的骨骼姿态下结果已与它逐位验证",
            ),
        ),
        default="MMD",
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
    "FAST": ("素模高帧率显示，照常用 Blender 播放和摆姿势", "SHADING_SOLID"),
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
        content = box.column(align=True)
        content.row(align=True).prop(settings, "preview_fast_content", expand=True)
        if settings.preview_fast_content != "MESH":
            content.label(text="绿 = 跟随骨骼，红 = 物理，黄 = 物理 + 骨骼")
        if settings.preview_fast_content != "RIGIDS":
            content.prop(settings, "preview_fast_tint")
    _draw_transport(box, settings, running)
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
        if settings.preview_solver_target == "PMX":
            body.label(text="PMX Editor 的默认重力是 9.81，本面板默认 9.8", icon="INFO")
        row = body.row(align=True)
        row.prop(settings, "preview_frequency")
        row.prop(settings, "preview_substeps")
        body.prop(settings, "preview_gravity")
        if settings.preview_display_mode != "FAST":
            body.prop(settings, "preview_update_rigids")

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
    SPX_OT_StartMMDPhysicsPreview,
    SPX_OT_StopMMDPhysicsPreview,
    SPX_OT_StopAllMMDPhysicsPreviews,
    SPX_OT_SetMMDPhysicsPreviewSelection,
    SPX_OT_RenumberMMDPhysicsPreviewModels,
    SPX_OT_ResetMMDPhysicsPreview,
    SPX_OT_ResetAllMMDPhysicsPreviews,
    SPX_OT_AlignMMDPhysicsToPose,
)
