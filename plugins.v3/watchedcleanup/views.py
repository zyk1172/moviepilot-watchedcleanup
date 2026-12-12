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
    "threshold": 90,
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
        toggle("dry_run", "仅预演（不改订阅、不删文件）"),
        alert(
            "关闭预演后，超线卷上符合条件的连续已看集将全部移除。其他插件可能联动处理原件和下载任务。",
            "warning",
        ),
        *[alert(message, "error") for message in errors],
        heading("监测范围"),
        field("VSelect", "roots", "媒体库目录", items=sorted(roots), **multi),
        grid(
            field("VTextField", "threshold", "使用率超过此值才清理", type="number", min=1, max=99, suffix="%"),
            field("VTextField", "cron", "定时检查（五段 Cron）", placeholder="0 * * * *"),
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
        grid(toggle("notify", "发送清理结果通知"), toggle("once", "保存后立即预演一次")),
        form_label("立即预演会忽略使用率阈值，结果请在插件详情页查看。", "text-caption text-medium-emphasis"),
    ]
    return [node("VForm", children=items)], dict(DEFAULTS)


def disks(rows):
    result = []
    for disk in rows:
        color = "warning" if disk["over"] else "primary"
        result.extend(
            [
                node(
                    "div",
                    children=[
                        label(" · ".join(disk["roots"]), "font-weight-medium"),
                        node("VChip", f"{disk['percent']:.2f}%", size="small", color=color),
                    ],
                    **{"class": "d-flex align-center justify-space-between ga-2 mt-3"},
                ),
                node(
                    "VProgressLinear",
                    modelValue=disk["percent"],
                    height=8,
                    rounded=True,
                    color=color,
                    **{"class": "my-2"},
                ),
                label(
                    f"已用 {size(disk['total'] - disk['free'])}   /   {size(disk['total'])}　可用 {size(disk['free'])}",
                    "text-caption text-medium-emphasis",
                ),
            ]
        )
    return result


def summary(report):
    if report["preview"]:
        return f"预演 · 可清理 {report['planned']} 集 · 文件合计 {size(report['estimate'])}"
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


def details(report):
    content = [alert(err, "warning") for err in report["errors"]]
    content.extend(label(msg) for msg in delta_text(report))
    if not report["rows"] and not report["errors"]:
        content.append(label("所选磁盘均未超过阈值，本轮未扫描 Plex。"))
    for row in report["rows"]:
        action = "已更新" if row.get("committed") else "计划"
        content.append(title(f"{row['name']}　{action}起始集 {row['old']} → {row['new']}"))
        if row["error"]:
            content.append(alert(row["error"], "error"))
        for item in row["files"]:
            number = f"E{item['first']:02}"
            if item["last"] != item["first"]:
                number += f"–E{item['last']:02}"
            status = "预演" if report["preview"] else item["status"]
            links = " · 仍有其他硬链接" if item["links"] > 1 else ""
            content.extend(
                [
                    label(f"{number}　{size(item['size'])} · {status}{links}"),
                    label(item["path"], "text-caption text-medium-emphasis mb-2"),
                ]
            )
        if row["note"]:
            content.append(label(row["note"], "text-caption text-medium-emphasis"))
    return content


def page(config, volumes, subs, history, errors):
    status = (
        "未启用"
        if not config.get("enabled")
        else ("仅预演" if config.get("dry_run") is not False else "正式清理")
    )
    content = [
        label(
            f"{status}　·　使用率超过 {config['threshold']}% 触发　·　{config['cron']}",
            "text-subtitle-2 font-weight-medium",
        ),
        *[alert(e, "warning") for e in errors],
    ]
    content.extend(disks(volumes))
    selected = [s for s in subs if selection(s) in (config.get("subscriptions") or [])]
    content.append(title(f"管理中的订阅 · {len(selected)}"))
    last = next((h for h in history if h["rows"]), None)
    for sub in selected:
        info = sub_item(sub)
        props = info["props"]
        row = next((r for r in last["rows"] if r["key"] == info["value"]), None) if last else None
        if row and row["files"]:
            count = sum(f["last"] - f["first"] + 1 for f in row["files"])
            props["subtitle"] += f" · 上次扫描 E{row['old']}–E{row['new'] - 1} 共 {count} 集 / " + size(
                sum(f["size"] for f in row["files"])
            )
        content.append(node("VListItem", title=info["title"], **props))
    if not selected:
        content.append(label("请在设置里选择需要管理的在订剧季。"))
    if not history:
        content.append(alert("在设置里勾选「保存后立即预演一次」，即可提前查看清理清单。"))
        return content
    content.extend(
        [
            title("最近一次检查"),
            label(history[0]["time"] + "　" + summary(history[0])),
            *details(history[0]),
            title("执行历史"),
        ]
    )
    panels = [
        node(
            "VExpansionPanel",
            children=[
                node("VExpansionPanelTitle", h["time"] + "　" + summary(h)),
                node("VExpansionPanelText", children=details(h)),
            ],
        )
        for h in history[1:]
    ]
    if panels:
        content.append(node("VExpansionPanels", children=panels, variant="accordion"))
    else:
        content.append(label("暂无更早记录"))
    return content


def dashboard(volumes, history):
    content = disks(volumes)
    if not volumes:
        content.append(label("未选择可用的媒体库目录"))
    for preview in (True, False):
        latest = next((r for r in history if r["preview"] == preview and r["rows"]), None)
        if latest:
            content.append(title(summary(latest)))
            content.append(label(latest["time"], "text-caption text-medium-emphasis"))
    return content
