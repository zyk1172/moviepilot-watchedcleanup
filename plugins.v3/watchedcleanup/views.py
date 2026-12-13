"""原生 Vuetify 配置、详情和仪表板。动态文本从不作为 HTML 输出。"""

from json import dumps

from .evidence import selection

DEFAULTS = {
    "enabled": False,
    "dry_run": True,
    "notify": True,
    "once": False,
    "server": "",
    "user": "",
    "trigger_mode": "storage",
    "threshold": 90,
    "episode_threshold": 20,
    "cron": "0 * * * *",
    "mapping": "",
    "roots": [],
    "subscriptions": [],
    "subscription_filter": "",
}


def size(value):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if abs(value) < 1024:
            return f"{value:.1f} {unit}" if unit != "B" else f"{value} B"
        value /= 1024
    return f"{value:.1f} EiB"


def node(component, text="", children=(), **props):
    return {"component": component, "props": props, "content": list(children), "text": str(text)}


def label(text, css="text-body-2"):
    return node("div", text, **{"class": css, "style": "overflow-wrap:anywhere"})


def title(text):
    return label(text, "text-subtitle-1 font-weight-bold mt-4 mb-2")


def alert(text, kind="info"):
    return node("VAlert", text, type=kind, variant="tonal", density="compact", **{"class": "my-2"})


def sub_item(sub):
    props = {"subtitle": f"从第 {sub.start_episode or 1} 集开始 · 共 {sub.total_episode or '未知'} 集"}
    if sub.poster and sub.poster.startswith(("https://", "http://")):
        props["prependAvatar"] = sub.poster
    return {"title": f"{sub.name}  S{sub.season:02} · #{sub.id}", "value": selection(sub), "props": props}


def form_label(text, css="text-body-2"):
    return node("VSheet", text, tag="span", color="transparent", **{"class": f"d-block {css}"})


def subscription_picker(subs):
    """使用宿主的多选按钮组，把现有订阅标识原样写回配置。"""
    if not subs:
        return [form_label("暂无可管理的在订剧季。", "text-body-2 text-medium-emphasis")]

    cards = []
    for sub in subs:
        item = sub_item(sub)
        poster = item["props"].get("prependAvatar")
        thumbnail = (
            node("VImg", src=poster, cover=True, width=32, height=44, alt="", **{"aria-hidden": True})
            if poster
            else node("VIcon", "mdi-television", size=19, **{"aria-hidden": True})
        )
        thumb = node(
            "VSheet",
            tag="span",
            children=[thumbnail],
            **{
                "class": "rounded d-flex align-center justify-center bg-surface-variant",
                "style": "width:32px;height:44px;flex:none;overflow:hidden",
            },
        )
        progress = f"S{sub.season:02} · 从 E{sub.start_episode or 1:02} 开始"
        # FormRender 将 show 作为表达式处理。只把剧名和季号作为 JSON 字符串字面量插入。
        search_text = dumps(f"{sub.name.lower()} s{sub.season:02} 第{sub.season}季")
        visible = f'{search_text}.includes(String(subscription_filter || "").trim().toLowerCase())'
        pressed = f'{{{{ (subscriptions || []).includes("{item["value"]}") }}}}'
        cards.append(
            node(
                "VBtn",
                value=item["value"],
                type="button",
                variant="outlined",
                height=64,
                minWidth=0,
                show=visible,
                title=f"{item['title']} · {item['props']['subtitle']}",
                **{"class": "rounded-lg text-none", "aria-pressed": pressed},
                children=[
                    node(
                        "VSheet",
                        tag="span",
                        color="transparent",
                        children=[
                            thumb,
                            node(
                                "VSheet",
                                tag="span",
                                color="transparent",
                                children=[
                                    form_label(sub.name, "text-body-2 font-weight-medium text-truncate"),
                                    form_label(progress, "text-caption text-truncate"),
                                ],
                                style="min-width:0",
                            ),
                        ],
                        **{
                            "class": "d-flex align-center ga-2 text-left px-2",
                            "style": "position:absolute;inset:0",
                        },
                    )
                ],
            )
        )
    return [
        node(
            "VTextField",
            model="subscription_filter",
            label="搜索剧名或季号",
            clearable=True,
            density="compact",
            prependInnerIcon="mdi-magnify",
            hideDetails=True,
            **{"class": "mb-3"},
        ),
        node(
            "VBtnToggle",
            model="subscriptions",
            multiple=True,
            selectedClass="bg-primary",
            children=cards,
            **{
                "role": "group",
                "aria-label": "选择要管理的剧季",
                "style": "display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,168px),1fr));"
                "gap:8px;height:auto;overflow:visible",
            },
        ),
        form_label("点击卡片勾选或取消，保存后生效。", "text-caption text-medium-emphasis mt-2"),
    ]


def form(servers, roots, subs, errors):
    def field(kind, key, name, **props):
        return node(kind, model=key, label=name, density="comfortable", **props)

    def toggle(key, name):
        return field("VSwitch", key, name, color="primary", hideDetails=True)

    def grid(*children):
        return node(
            "VRow", children=[node("VCol", children=[child], cols=12, sm=6) for child in children], dense=True
        )

    def heading(text):
        return form_label(text, "text-subtitle-1 font-weight-bold mt-4 mb-2")

    multi = dict(multiple=True, chips=True, closableChips=True, clearable=True, noDataText="没有可选项")
    items = [
        heading("插件状态"),
        node(
            "VBtnToggle",
            model="enabled",
            mandatory=True,
            density="comfortable",
            variant="outlined",
            selectedClass="bg-primary",
            **{"role": "group", "aria-label": "插件状态", "class": "mb-2"},
            children=[
                node(
                    "VBtn",
                    "停用插件",
                    value=False,
                    type="button",
                    **{"aria-pressed": "{{ enabled === false }}"},
                ),
                node(
                    "VBtn",
                    "启用插件",
                    value=True,
                    type="button",
                    prependIcon="mdi-power",
                    **{"aria-pressed": "{{ enabled === true }}"},
                ),
            ],
        ),
        toggle("dry_run", "仅检查（保留订阅和文件）"),
        alert(
            "关闭「仅检查」后，达到触发条件时会移除符合规则的连续已看集。其他插件可能联动处理原件和下载任务。",
            "warning",
        ),
        *[alert(message, "error") for message in errors],
        heading("监测范围"),
        field("VSelect", "roots", "媒体库目录", items=sorted(roots), **multi),
        heading("定时检查"),
        field("VTextField", "cron", "检查时间（五段 Cron）", placeholder="0 * * * *"),
        form_label("清理触发条件", "text-body-2 font-weight-medium mb-2"),
        node(
            "VBtnToggle",
            model="trigger_mode",
            mandatory=True,
            density="comfortable",
            variant="outlined",
            selectedClass="bg-primary",
            **{"role": "group", "aria-label": "清理触发条件", "class": "mb-3"},
            children=[
                node(
                    "VBtn",
                    "按存储使用率",
                    value="storage",
                    type="button",
                    **{"aria-pressed": "{{ trigger_mode === 'storage' }}"},
                ),
                node(
                    "VBtn",
                    "按订阅在库集数",
                    value="episodes",
                    type="button",
                    **{"aria-pressed": "{{ trigger_mode === 'episodes' }}"},
                ),
            ],
        ),
        field(
            "VTextField",
            "threshold",
            "存储使用率超过",
            type="number",
            min=1,
            max=99,
            suffix="%",
            show="trigger_mode === 'storage'",
        ),
        field(
            "VTextField",
            "episode_threshold",
            "单个订阅在库超过",
            type="number",
            min=1,
            max=99999,
            suffix="集",
            show="trigger_mode === 'episodes'",
            hint="从订阅起始集计算，按所选媒体库中的实际文件去重。",
            persistentHint=True,
        ),
        heading("观看记录"),
        grid(
            field("VSelect", "server", "Plex 服务器", items=sorted(servers)),
            field("VTextField", "user", "Plex 用户名或账号 ID", placeholder="留空使用 MP 连接账号"),
        ),
        field(
            "VTextarea",
            "mapping",
            "路径映射（可选，每行一组）",
            rows=2,
            autoGrow=True,
            placeholder="/plex/剧集 => /media/剧集",
            hint="左侧填 Plex 路径，右侧填 MoviePilot 容器路径。相同时留空。",
            persistentHint=True,
        ),
        heading("在订剧集"),
        *subscription_picker(subs),
        grid(toggle("notify", "发送清理结果通知"), toggle("once", "保存后检查可清理文件")),
        form_label("保存后会检查所有选定卷，结果可在插件详情页查看。", "text-caption text-medium-emphasis"),
    ]
    return [node("VForm", children=items)], dict(DEFAULTS)


def summary(report):
    if report["preview"]:
        return f"检查 · 可清理 {report['planned']} 集 · 文件合计 {size(report['estimate'])}"
    return f"执行 · 已移除 {report['removed']} 集 · 文件合计 {size(report['bytes'])}"


def delta_text(report):
    messages = []
    for disk in report["disks"]:
        if "delta" in disk:
            change = f"可用空间变化 {size(disk['delta'])}"
            if "later" in disk:
                change += f"　复测 {size(disk['later'])}"
            messages.append(" · ".join(disk["roots"]) + "　" + change)
    return messages


def chip(text, icon, color="primary"):
    return node("VChip", text, prependIcon=f"mdi-{icon}", color=color, size="small", variant="tonal")


def row_layout(*children):
    return node("div", children=children, **{"class": "d-flex flex-wrap align-center ga-2"})


def card_grid(children, width=165):
    return node(
        "div",
        children=children,
        style=f"display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,{width}px),1fr));gap:8px",
    )


def action_button(text, icon, api, *, method="GET", params=None, **props):
    button = node("VBtn", text, prependIcon=f"mdi-{icon}", size="small", **props)
    button["events"] = {"click": {"api": api, "method": method, "params": params or {}}}
    return button


def controls(config, state, plugin_id):
    enabled = config.get("enabled") is True
    preview = config.get("dry_run") is not False
    busy = state["queued"] or state["running"]
    endpoint = f"plugin/{plugin_id}"
    mode = chip("仅检查", "file-search-outline") if preview else chip("正式清理", "broom", "warning")
    activity = (
        chip("执行中", "progress-clock")
        if state["running"]
        else chip("已提交", "clock-outline")
        if state["queued"]
        else chip("插件已停用", "pause-circle-outline", "secondary")
        if not enabled
        else chip("已启用", "check-circle-outline", "success")
    )
    trigger_mode = config.get("trigger_mode", "storage")
    condition = {
        "storage": f"存储使用率超过 {config['threshold']}% 时触发",
        "episodes": f"单个订阅在库超过 {config['episode_threshold']} 集时触发",
    }.get(trigger_mode, "清理条件无效")
    return node(
        "VCard",
        variant="outlined",
        style="border-color:rgba(var(--v-border-color),var(--v-border-opacity))",
        **{"class": "pa-3 mb-3"},
        children=[
            row_layout(activity, mode, label(condition)),
            node(
                "div",
                **{"class": "mt-2"},
                children=[
                    row_layout(
                        action_button(
                            "手动执行",
                            "play",
                            f"{endpoint}/run-once",
                            method="POST",
                            params={"preview": False},
                            color="primary",
                            variant="flat",
                            disabled=busy or not enabled,
                        ),
                        action_button(
                            "检查可清理文件",
                            "file-search-outline",
                            f"{endpoint}/run-once",
                            method="POST",
                            params={"preview": True},
                            variant="tonal",
                            disabled=busy,
                        ),
                        action_button("刷新结果", "refresh", f"{endpoint}/run-status", variant="text"),
                    )
                ],
            ),
            label(
                "手动执行沿用当前清理条件和「仅检查」设置。「检查可清理文件」会扫描所有选定卷。",
                "text-caption text-medium-emphasis mt-2",
            ),
            *([alert(state["error"], "error")] if state["error"] else []),
        ],
    )


def overview_disk(disk):
    color = "warning" if disk["over"] else "primary"
    return node(
        "VCard",
        variant="outlined",
        style="border-color:rgba(var(--v-border-color),var(--v-border-opacity))",
        **{"class": "pa-3"},
        children=[
            row_layout(
                chip(f"{disk['percent']:.2f}%", "harddisk", color),
                label(f"可用 {size(disk['free'])} / {size(disk['total'])}", "text-caption"),
            ),
            node(
                "VProgressLinear",
                modelValue=disk["percent"],
                height=5,
                rounded=True,
                color=color,
                **{"class": "my-2"},
            ),
            label(" · ".join(disk["roots"]), "text-caption text-medium-emphasis"),
        ],
    )


def outcome(report):
    count = len(report["errors"]) + sum(bool(row["error"]) for row in report["rows"])
    if count:
        return chip(f"{count} 项异常", "alert-circle-outline", "warning")
    condition = report.get("condition", {})
    rows = report["rows"]
    if (
        condition.get("mode") == "episodes"
        and rows
        and all(row.get("episode_count", float("inf")) <= condition["limit"] for row in rows)
    ):
        return chip("未超过集数阈值", "counter", "secondary")
    if (
        condition.get("mode", "storage") == "storage"
        and report["disks"]
        and not rows
        and not any(disk["over"] for disk in report["disks"])
    ):
        return chip("未达阈值", "gauge-empty", "secondary")
    if report["preview"]:
        return chip("检查完成", "file-search-outline")
    if report["removed"]:
        return chip("清理完成", "check-circle-outline", "success")
    return chip("无文件移除", "information-outline", "secondary")


def panel(heading, content):
    return node(
        "VExpansionPanel",
        children=[
            node("VExpansionPanelTitle", children=[heading], **{"class": "py-2", "style": "min-height:48px"}),
            node("VExpansionPanelText", children=content, eager=False),
        ],
    )


def panels(children):
    return node("VExpansionPanels", children=children, variant="accordion")


def counts(report):
    delta = [disk.get("later", disk.get("delta")) for disk in report["disks"]]
    samples = [value for value in delta if value is not None]
    episodes = report["planned"] if report["preview"] else report["removed"]
    total = report["estimate"] if report["preview"] else report["bytes"]
    return card_grid(
        [
            metric("可清理剧集" if report["preview"] else "已移除剧集", f"{episodes} 集", "television-play"),
            metric("文件容量", size(total), "file-video-outline"),
            metric("可用空间变化", signed_size(sum(samples)) if samples else "—", "harddisk"),
        ],
        102,
    )


def signed_size(value):
    return ("+" if value > 0 else "") + size(value)


def metric(name, value, icon):
    return node(
        "VCard",
        variant="flat",
        style="background:rgba(var(--v-theme-primary),.08)",
        **{"class": "pa-2"},
        children=[
            row_layout(
                node("VIcon", f"mdi-{icon}", size=18, color="primary"),
                label(value, "text-subtitle-1 font-weight-bold"),
            ),
            label(name, "text-caption text-medium-emphasis"),
        ],
    )


def episode_row(item, preview):
    first, last = item["first"], item["last"]
    episode = f"E{first:02}" if first == last else f"E{first:02}–E{last:02}"
    status = "符合清理条件" if preview else item["status"]
    icon, color = {
        "符合清理条件": ("file-search-outline", "primary"),
        "已移除": ("check-circle-outline", "success"),
        "文件已不存在": ("file-remove-outline", "secondary"),
        "等待重新核验": ("alert-circle-outline", "warning"),
    }.get(status, ("clock-outline", "secondary"))
    fields = [
        label(episode, "text-body-2 font-weight-bold"),
        chip(status, icon, color),
        label(size(item["size"]), "text-caption"),
    ]
    if item["links"] > 1:
        fields.append(chip("硬链接", "link-variant", "secondary"))
    return node(
        "div",
        children=[row_layout(*fields), label(item["path"], "text-caption text-medium-emphasis")],
        **{"class": "py-2"},
    )


def series_panel(report, row):
    preview = report["preview"]
    files = row["files"]
    finished = sum(f["last"] - f["first"] + 1 for f in files if f["status"] == "已移除")
    if row["error"]:
        status = chip("有异常", "alert-circle-outline", "warning")
    elif "episode_count" in row and row["episode_count"] <= report["condition"]["limit"]:
        status = chip("未超过阈值", "counter", "secondary")
    elif preview and files:
        status = chip(f"可清理 {sum(f['last'] - f['first'] + 1 for f in files)} 集", "file-search-outline")
    elif finished:
        status = chip(f"移除 {finished} 集", "check-circle-outline", "success")
    elif files and all(f["status"] == "文件已不存在" for f in files):
        status = chip("待办已处理", "check-circle-outline", "success")
    else:
        status = chip("已跳过", "minus-circle-outline", "secondary")
    heading = row_layout(label(row["name"], "text-body-2 font-weight-bold"), status)
    if row.get("retained_torrent"):
        heading["content"].append(chip("整包保留", "package-variant-closed", "warning"))
    if "episode_count" in row:
        heading["content"].append(label(f"在库 {row['episode_count']} 集", "text-caption"))
    if row["new"] != row["old"]:
        action = "已推进" if row.get("committed") else "计划"
        heading["content"].append(label(f"{action} E{row['old']:02} → E{row['new']:02}", "text-caption"))
    content = [alert(row["error"], "warning")] if row["error"] else []
    if row["note"]:
        content.append(label(row["note"], "text-caption text-medium-emphasis"))
    content.extend(episode_row(item, preview) for item in files)
    if not content:
        content.append(label("没有符合条件的文件。", "text-caption"))
    return panel(heading, content)


def report_details(report):
    content = [alert(err, "warning") for err in report["errors"]]
    for disk in report["disks"]:
        if "delta" in disk:
            changes = [chip(signed_size(disk["delta"]), "harddisk", "secondary")]
            if "later" in disk:
                changes.append(chip(f"复测 {signed_size(disk['later'])}", "refresh", "secondary"))
            content.append(row_layout(label(" · ".join(disk["roots"]), "text-caption"), *changes))
    if report["rows"]:
        content.append(panels([series_panel(report, row) for row in report["rows"]]))
    return content


def report_caption(report):
    trigger = {"manual": "手动", "scheduled": "定时"}.get(report.get("trigger"))
    return " · ".join(
        part for part in (report["time"], trigger, "检查" if report["preview"] else "清理") if part
    )


def page(config, volumes, subs, history, errors, state, plugin_id):
    content = [
        controls(config, state, plugin_id),
        *[alert(e, "warning") for e in errors],
    ]
    if history:
        latest = history[0]
        content.extend(
            [
                title("最近一轮"),
                row_layout(outcome(latest), label(report_caption(latest), "text-caption text-medium-emphasis")),
                node("div", children=[counts(latest)], **{"class": "my-2"}),
                *report_details(latest),
            ]
        )
    else:
        content.append(alert("暂无记录。可以先检查可清理文件。"))

    if volumes:
        content.extend([title("存储使用率"), card_grid([overview_disk(disk) for disk in volumes], 230)])

    selected = [s for s in subs if selection(s) in (config.get("subscriptions") or [])]
    content.extend(
        [
            title("订阅与历史"),
            panels(
                [
                    panel(
                        row_layout(
                            node("VIcon", "mdi-television-guide", size=18),
                            label(f"管理中的订阅 · {len(selected)}"),
                        ),
                        [
                            node("VListItem", density="compact", title=info["title"], **info["props"])
                            for sub in selected
                            if (info := sub_item(sub))
                        ]
                        or [label("请在设置里选择需要管理的在订剧季。")],
                    ),
                    panel(
                        row_layout(
                            node("VIcon", "mdi-history", size=18),
                            label(f"执行历史 · {max(0, len(history) - 1)}"),
                        ),
                        [
                            panels(
                                [
                                    panel(
                                        row_layout(
                                            outcome(report),
                                            label(report_caption(report), "text-caption"),
                                            label(summary(report), "text-caption"),
                                        ),
                                        [counts(report), *report_details(report)],
                                    )
                                    for report in history[1:]
                                ]
                            )
                        ]
                        if len(history) > 1
                        else [label("暂无更早记录。")],
                    ),
                ]
            ),
        ]
    )
    return content


def dashboard(volumes, history):
    content = (
        [card_grid([overview_disk(disk) for disk in volumes], 230)]
        if volumes
        else [
            label("未选择可用的媒体库目录"),
        ]
    )
    if history:
        latest = history[0]
        content.extend(
            [
                row_layout(outcome(latest), label(report_caption(latest), "text-caption")),
                counts(latest),
            ]
        )
    return content
