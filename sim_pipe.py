from matplotlib import patches
import win32pipe
import win32file
import pywintypes
import subprocess
import matplotlib.animation as animation
import matplotlib.pyplot as plt
from datetime import datetime  # 导入时间模块

import time
import json
import sys
import numpy as np
import threading
import queue
import os

# 中文字体设置
plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei']
plt.rcParams['axes.unicode_minus'] = False

# 全局变量
is_paused = False
current_frame = 0
total_frames = 0
is_listening = True
result_queue = queue.Queue()
# 分离两个管道句柄（纯同步模式）
hPipe_send = None  # 发送命令用：ClientToServerPipe
hPipe_listen = None  # 监听结果用：ServerToClientPipe

# ========================= 可视化相关全局变量 =========================
# 编队数据缓存：{ formation_id: { frame_id: { "nodes": [...], "formation_type": N } } }
formation_data = {}
# 存储初始输入命令数据（编队配置信息）
cmd_cache = {
    "formations": [],       # 编队初始配置列表
    "cmd_info": {}          # 命令基本信息
}
# 实时动画相关
ani = None
fig = None
viz_lock = threading.Lock()
# 编队颜色映射
FORMATION_COLORS = ['#1f77b4', '#ff7f0e', '#2ca02c', '#d62728',
                    '#9467bd', '#8c564b', '#e377c2', '#7f7f7f']

# 命令文件映射
CMD_FILE_MAP = {
    "1": "cmd_json_1.json",
    "2": "cmd_json_2.json",
    "3": "cmd_json_3.json",
    "4": "cmd_json_4.json",
    "5": "cmd_json_1_for.json",
    "6": "cmd_json_test.json",
    "7": "cmd_json_power_test.json",
    "8": "cmd_json_freq_test.json",
    "9": "cmd_json_2_format.json",
    "10": "cmd_json_addnode.json",
    "11": "cmd_formation_start.json",
    "12": "cmd_formation_cal1.json",
    "13": "cmd_formation_cal2.json",
    "14": "cmd_formation_pause.json",
    "15": "cmd_formation_end.json"
}

# 管道名称常量（与服务端对应）
PIPE_NAME_CLIENT_TO_SERVER = r"\\.\pipe\ClientToServerPipe"  # 发送命令
PIPE_NAME_SERVER_TO_CLIENT = r"\\.\pipe\ServerToClientPipe"  # 监听结果

# ========================= 编队可视化类与函数 =========================

# 编队类型名称映射
FORMATION_TYPE_NAMES = {
    1: "楔形", 2: "纵队", 3: "横队",
    4: "菱形", 5: "三角形", 6: "圆形"
}


def _get_formation_offsets(formation_type, num_nodes, interval=10.0):
    """
    根据编队类型计算各节点相对于编队中心的理想偏移 (rel_x, rel_y)
    返回: [(dx1, dy1), (dx2, dy2), ...]
    """
    offsets = []
    if formation_type == 2:  # 纵队 — 沿前进方向排列
        for i in range(num_nodes):
            offsets.append((0.0, -i * interval))
    elif formation_type == 3:  # 横队 — 垂直前进方向排列
        half = (num_nodes - 1) / 2.0
        for i in range(num_nodes):
            offsets.append(((i - half) * interval, 0.0))
    elif formation_type == 4:  # 菱形
        offsets.append((0.0, 0.0))  # 中心
        row = 1
        while len(offsets) < num_nodes:
            for j in range(-row, row + 1):
                if len(offsets) < num_nodes:
                    offsets.append((j * interval, -row * interval))
            row += 1
    elif formation_type == 1 or formation_type == 5:  # 楔形/三角形
        row = 0
        while len(offsets) < num_nodes:
            for j in range(-row, row + 1):
                if len(offsets) < num_nodes:
                    offsets.append((j * interval, -row * interval))
            row += 1
    else:  # 默认：纵队
        for i in range(num_nodes):
            offsets.append((0.0, -i * interval))
    return offsets[:num_nodes]


def visualize_formation_static(formation_id=None):
    """
    静态可视化编队数据 — 绘制所有帧的轨迹和当前编队状态
    """
    global formation_data

    if not formation_data:
        print("没有可用的编队数据！请先发送编队命令并等待监听数据。")
        return

    # 选择编队
    if formation_id is None:
        formation_id = list(formation_data.keys())[0]
        print(f"未指定编队ID，使用第一个：编队 {formation_id}")

    fid_str = str(formation_id)
    if fid_str not in formation_data:
        print(f"编队 {formation_id} 不存在！可用ID：{list(formation_data.keys())}")
        return

    frames = formation_data[fid_str]
    if not frames:
        print(f"编队 {formation_id} 无数据！")
        return

    sorted_frames = sorted(frames.items(), key=lambda x: x[0])
    frame_ids = [f[0] for f in sorted_frames]

    # 提取所有节点的轨迹
    node_tracks = {}  # {node_id: [(lon, lat), ...]}
    for fid, fdata in sorted_frames:
        for node in fdata.get("nodes", []):
            nid = node.get("node_id", 0)
            if nid not in node_tracks:
                node_tracks[nid] = []
            node_tracks[nid].append((node.get("lon", 0), node.get("lat", 0)))

    # 获取编队配置
    fm_cfg = _get_formation_config(fid_str)

    fig = plt.figure(figsize=(16, 10))
    fig.suptitle(f'编队 {formation_id} — 编队变换仿真结果'
                 f'（类型: {FORMATION_TYPE_NAMES.get(fm_cfg.get("formation_type", "?"), "?")}, '
                 f'{fm_cfg.get("num_uavs", "?")}架UAV）', fontsize=14)

    # ——— 左图：2D轨迹总览 ———
    ax1 = plt.subplot(2, 3, (1, 3))
    color_idx = 0
    for nid in sorted(node_tracks.keys()):
        track = node_tracks[nid]
        lons = [p[0] for p in track]
        lats = [p[1] for p in track]
        color = FORMATION_COLORS[color_idx % len(FORMATION_COLORS)]
        ax1.plot(lons, lats, '-', color=color, linewidth=1.5, alpha=0.8,
                 label=f'UAV {nid}')
        # 起点和终点标记
        if len(track) > 1:
            ax1.scatter(lons[0], lats[0], c=color, marker='o', s=40)
            ax1.scatter(lons[-1], lats[-1], c=color, marker='s', s=40)
        elif len(track) == 1:
            ax1.scatter(lons[0], lats[0], c=color, marker='o', s=40)
        color_idx += 1

    # 标记编队中心初始位置
    if fm_cfg:
        ax1.scatter(fm_cfg.get("pos_lon", 0), fm_cfg.get("pos_lat", 0),
                    c='red', marker='*', s=200, zorder=5, label='编队中心')

    ax1.set_xlabel('经度(°)'); ax1.set_ylabel('纬度(°)')
    ax1.set_title(f'UAV轨迹总览（{len(frame_ids)}帧）')
    ax1.legend(loc='upper right', fontsize=7)
    ax1.grid(True)
    ax1.set_aspect('equal')

    # ——— 右上：最后一帧编队快照 ———
    ax2 = plt.subplot(2, 3, 4)
    last_frame = sorted_frames[-1][1]
    _draw_formation_snapshot(ax2, last_frame, fm_cfg,
                             title=f'最终帧 #{sorted_frames[-1][0]} 编队快照')

    # ——— 右中：编队误差柱状图 ———
    ax3 = plt.subplot(2, 3, 5)
    errors = []
    nids_list = []
    for node in last_frame.get("nodes", []):
        nids_list.append(node.get("node_id", 0))
        errors.append(node.get("formation_error", 0))
    colors = [FORMATION_COLORS[i % len(FORMATION_COLORS)]
              for i in range(len(nids_list))]
    ax3.bar(nids_list, errors, color=colors)
    ax3.set_xlabel('节点ID'); ax3.set_ylabel('编队误差(m)')
    ax3.set_title('最终帧各节点编队保持误差')
    ax3.grid(True, axis='y')

    # ——— 右下：帧数统计 ———
    ax4 = plt.subplot(2, 3, 6)
    ax4.axis('off')
    info_lines = [
        f"编队ID: {formation_id}",
        f"编队类型: {FORMATION_TYPE_NAMES.get(fm_cfg.get('formation_type', '?'), '?')}",
        f"UAV数量: {fm_cfg.get('num_uavs', '?')}",
        f"总帧数: {len(frame_ids)}",
        f"帧范围: #{min(frame_ids)} - #{max(frame_ids)}",
        f"初始航向: {fm_cfg.get('init_heading', '?')}°",
        f"初始速度: {fm_cfg.get('init_speed', '?')} m/s",
        f"节点间距: {fm_cfg.get('interval', '?')} m",
        "",
        f"最终帧编队误差:",
    ]
    for node in last_frame.get("nodes", []):
        info_lines.append(
            f"  UAV {node.get('node_id', 0)}: "
            f"误差={node.get('formation_error', 0):.2f}m, "
            f"航向={node.get('heading', 0):.1f}°")
    info_text = "\n".join(info_lines)
    ax4.text(0.05, 0.95, info_text, transform=ax4.transAxes,
             fontsize=9, verticalalignment='top', fontfamily='monospace')

    plt.tight_layout()
    plt.show()


def _draw_formation_snapshot(ax, frame_data, fm_cfg, title="编队快照"):
    """在指定axes上绘制单个帧的编队快照"""
    nodes = frame_data.get("nodes", [])
    if not nodes:
        return

    lons = [n.get("lon", 0) for n in nodes]
    lats = [n.get("lat", 0) for n in nodes]
    nids = [n.get("node_id", 0) for n in nodes]

    # 绘制理想编队位置（target）
    ft = fm_cfg.get("formation_type",
                    frame_data.get("formation_type", 2))
    interval = fm_cfg.get("interval", 10.0)
    ideal_offsets = _get_formation_offsets(ft, len(nodes), interval)
    # 计算理想位置需基于编队中心
    center_lon = fm_cfg.get("pos_lon", np.mean(lons))
    center_lat = fm_cfg.get("pos_lat", np.mean(lats))
    # 近似转换：1°≈111km, 用interval的经纬度近似
    deg_per_m = 1.0 / 111000.0

    ideal_lons = []
    ideal_lats = []
    for dx, dy in ideal_offsets:
        ideal_lons.append(center_lon + dx * deg_per_m)
        ideal_lats.append(center_lat + dy * deg_per_m)

    # 绘制理想编队（空心标记+虚线连接）
    ax.scatter(ideal_lons, ideal_lats, c='gray', marker='o', s=60,
               facecolors='none', linewidths=1, label='理想位置', zorder=2)
    for i in range(len(ideal_lons)):
        for j in range(i + 1, len(ideal_lons)):
            ax.plot([ideal_lons[i], ideal_lons[j]],
                    [ideal_lats[i], ideal_lats[j]],
                    'gray', linewidth=0.5, linestyle='--', alpha=0.4, zorder=1)

    # 绘制实际位置（实心标记+实线连接）
    for i, (lon, lat, nid) in enumerate(zip(lons, lats, nids)):
        color = FORMATION_COLORS[nid % len(FORMATION_COLORS)]
        ax.scatter(lon, lat, c=color, marker='o', s=80, zorder=4)
        ax.annotate(f"{nid}", (lon, lat), textcoords="offset points",
                    xytext=(4, 4), fontsize=7, zorder=5)
        # 误差连线（从理想到实际）
        if i < len(ideal_lons):
            ax.plot([ideal_lons[i], lon], [ideal_lats[i], lat],
                    'r-', linewidth=0.5, alpha=0.5, zorder=3)

    # 实际节点之间的连接线
    for i in range(len(lons)):
        for j in range(i + 1, len(lons)):
            ax.plot([lons[i], lons[j]], [lats[i], lats[j]],
                    'b-', linewidth=0.3, alpha=0.3, zorder=2)

    ax.set_xlabel('经度(°)'); ax.set_ylabel('纬度(°)')
    ax.set_title(title)
    ax.grid(True)
    ax.set_aspect('equal')


def _get_formation_config(fid_str):
    """从cmd_cache获取特定编队的配置"""
    for fm in cmd_cache.get("formations", []):
        if str(fm.get("formation_id", "")) == fid_str:
            return fm
    return {}


def visualize_formation_config():
    """
    可视化编队初始配置 — 显示各编队的预设位置和理想编队形状
    """
    formations = cmd_cache.get("formations", [])
    if not formations:
        print("没有缓存的编队配置数据！请先发送编队命令（如: 11）。")
        return

    n_fms = len(formations)
    cols = min(3, n_fms)
    rows = (n_fms + cols - 1) // cols

    fig, axes = plt.subplots(rows, cols, figsize=(6 * cols, 6 * rows))
    fig.suptitle('编队初始配置 — 理想编队布局', fontsize=14)

    if n_fms == 1:
        axes = [axes]
    elif rows == 1:
        axes = axes.flatten() if hasattr(axes, 'flatten') else [axes]
    else:
        axes = axes.flatten()

    for idx, fm in enumerate(formations):
        ax = axes[idx]
        fid = fm.get("formation_id", "?")
        ftype = fm.get("formation_type", "?")
        num_uavs = fm.get("num_uavs", 0)
        interval = fm.get("interval", 10.0)
        center_lon = fm.get("pos_lon", 0)
        center_lat = fm.get("pos_lat", 0)
        heading = fm.get("init_heading", 0)

        offsets = _get_formation_offsets(ftype, num_uavs, interval)
        deg_per_m = 1.0 / 111000.0

        lons, lats, labels = [], [], []
        for i, (dx, dy) in enumerate(offsets):
            lon = center_lon + dx * deg_per_m
            lat = center_lat + dy * deg_per_m
            lons.append(lon)
            lats.append(lat)
            labels.append(str(i))

        # 绘制节点
        for i in range(len(lons)):
            color = FORMATION_COLORS[i % len(FORMATION_COLORS)]
            ax.scatter(lons[i], lats[i], c=color, marker='o', s=100, zorder=3)
            ax.annotate(labels[i], (lons[i], lats[i]),
                        textcoords="offset points", xytext=(5, 5), fontsize=8)
        # 节点间连线
        for i in range(len(lons)):
            for j in range(i + 1, len(lons)):
                ax.plot([lons[i], lons[j]], [lats[i], lats[j]],
                        'gray', linewidth=0.5, alpha=0.5, zorder=1)

        # 编队中心
        ax.scatter(center_lon, center_lat, c='red', marker='*', s=200,
                   zorder=5, label='编队中心')

        # 航向箭头
        heading_rad = np.radians(90 - heading)  # 从正北顺时针
        arrow_len = interval * num_uavs * 0.3 * deg_per_m
        ax.arrow(center_lon, center_lat,
                 arrow_len * np.cos(heading_rad),
                 arrow_len * np.sin(heading_rad),
                 head_width=interval * 0.05 * deg_per_m,
                 head_length=interval * 0.1 * deg_per_m,
                 fc='red', ec='red', alpha=0.7, zorder=4)

        ax.set_xlabel('经度(°)'); ax.set_ylabel('纬度(°)')
        ax.set_title(f'编队{fid}: {FORMATION_TYPE_NAMES.get(ftype, "?")} '
                     f'({num_uavs}UAV, 航向{heading}°)')
        ax.grid(True)
        ax.set_aspect('equal')

    # 隐藏多余的子图
    for idx in range(n_fms, len(axes)):
        axes[idx].set_visible(False)

    # 打印配置信息
    print("\n===== 编队初始配置 =====")
    cmd_info = cmd_cache.get("cmd_info", {})
    print(f"命令类型: cmd={cmd_info.get('cmd', '?')}, sim_type={cmd_info.get('sim_type', '?')}")
    for fm in formations:
        print(f"\n编队 {fm.get('formation_id', '?')}:")
        print(f"  类型: {FORMATION_TYPE_NAMES.get(fm.get('formation_type', '?'), '?')}")
        print(f"  UAV数: {fm.get('num_uavs', '?')}")
        print(f"  中心: ({fm.get('pos_lon', 0):.6f}°, {fm.get('pos_lat', 0):.6f}°)")
        print(f"  航向: {fm.get('init_heading', '?')}°  速度: {fm.get('init_speed', '?')} m/s")
        print(f"  间距: {fm.get('interval', '?')}m  碰撞半径: {fm.get('collision_radius', '?')}m")
    print("========================\n")

    plt.tight_layout()
    plt.show()


def launch_formation_viewer(refresh_ms=200):
    """
    自动启动多编队实时监控窗口（非阻塞，单Plot）
    所有编队同屏绘制，每帧清空重绘，只显示编队ID和节点ID
    """
    global ani, fig, formation_data

    plt.ion()

    fig, ax = plt.subplots(figsize=(10, 8))
    ax.set_xlabel('经度(°)')
    ax.set_ylabel('纬度(°)')
    ax.set_title('等待数据...')
    ax.grid(True)
    ax.set_aspect('equal')

    # 轨迹历史（用于拖尾）
    track_history = {}  # {fid_str: {nid: [(lon, lat), ...]}}

    def refresh():
        with viz_lock:
            if not formation_data:
                return

            # 清空上一帧的全部绘制内容
            ax.clear()
            ax.set_xlabel('经度(°)')
            ax.set_ylabel('纬度(°)')
            ax.grid(True)
            ax.set_aspect('equal')

            fids = sorted(formation_data.keys(),
                          key=lambda x: int(x) if x.isdigit() else 0)

            latest_fid = 0
            all_xs, all_ys = [], []

            for fi, fid_str in enumerate(fids):
                frames = formation_data[fid_str]
                if not frames:
                    continue

                # 取最新帧
                sorted_frames = sorted(frames.items(), key=lambda x: x[0])
                fid_val, latest_frame = sorted_frames[-1]
                latest_fid = max(latest_fid, fid_val)
                nodes = latest_frame.get("nodes", [])

                fm_color = FORMATION_COLORS[fi % len(FORMATION_COLORS)]

                # 初始化轨迹
                if fid_str not in track_history:
                    track_history[fid_str] = {}

                xs, ys = [], []
                for node in nodes:
                    nid = node.get("node_id", 0)
                    lon = node.get("lon", 0)
                    lat = node.get("lat", 0)
                    xs.append(lon)
                    ys.append(lat)
                    all_xs.append(lon)
                    all_ys.append(lat)

                    # 记录轨迹
                    if nid not in track_history[fid_str]:
                        track_history[fid_str][nid] = []
                    track_history[fid_str][nid].append((lon, lat))

                    # 节点圆点
                    ax.scatter(lon, lat, c=fm_color, s=80, zorder=3,
                               edgecolors='black', linewidths=0.5)
                    # 只标注节点ID
                    ax.annotate(f"{nid}", (lon, lat),
                                textcoords="offset points", xytext=(4, 4),
                                fontsize=7, zorder=4)

                # 编队内部节点连线
                for i in range(len(xs)):
                    for j in range(i + 1, len(xs)):
                        ax.plot([xs[i], xs[j]], [ys[i], ys[j]],
                                color=fm_color, linewidth=0.4, alpha=0.35, zorder=2)

                # 编队ID标签（标注在编队中心）
                if xs:
                    cx, cy = np.mean(xs), np.mean(ys)
                    ax.annotate(f"编队{fid_str}", (cx, cy), fontsize=9,
                                fontweight='bold', color=fm_color,
                                ha='center', va='center',
                                bbox=dict(boxstyle='round,pad=0.2',
                                          facecolor='white', alpha=0.85))

                # 轨迹拖尾（最近50帧）
                for nid, track in track_history[fid_str].items():
                    if len(track) > 1:
                        trail = track[-50:]
                        tlons = [p[0] for p in trail]
                        tlats = [p[1] for p in trail]
                        ax.plot(tlons, tlats, '-', color=fm_color,
                                linewidth=0.6, alpha=0.3, zorder=1)

            # 自适应视图范围
            if all_xs:
                margin = 0.0002  # 约20m边距
                ax.set_xlim(min(all_xs) - margin, max(all_xs) + margin)
                ax.set_ylim(min(all_ys) - margin, max(all_ys) + margin)

            ax.set_title(f'编队实时监控 | 帧#{latest_fid}')
            fig.canvas.draw_idle()

    timer = fig.canvas.new_timer(interval=refresh_ms)
    timer.add_callback(refresh)
    timer.start()

    plt.show(block=False)
    print(f"[可视化] 单图编队监控窗口已启动（{refresh_ms}ms刷新）")
    return timer


def visualize_formation_static(formation_id=None):
    """
    静态轨迹总览 — 弹出独立窗口，绘制所有UAV完整轨迹
    """
    global formation_data

    if not formation_data:
        print("没有可用的编队数据！")
        return

    if formation_id is None:
        formation_id = list(formation_data.keys())[0]

    fid_str = str(formation_id)
    if fid_str not in formation_data:
        print(f"编队 {formation_id} 不存在！")
        return

    frames = formation_data[fid_str]
    sorted_frames = sorted(frames.items(), key=lambda x: x[0])

    # 提取轨迹
    node_tracks = {}
    for _, fdata in sorted_frames:
        for node in fdata.get("nodes", []):
            nid = node.get("node_id", 0)
            if nid not in node_tracks:
                node_tracks[nid] = []
            node_tracks[nid].append((node.get("lon", 0), node.get("lat", 0)))

    sfig, sax = plt.subplots(figsize=(10, 8))
    sfig.suptitle(f'编队{formation_id} 轨迹总览', fontsize=12)
    for nid in sorted(node_tracks.keys()):
        track = node_tracks[nid]
        lons, lats = [p[0] for p in track], [p[1] for p in track]
        color = FORMATION_COLORS[nid % len(FORMATION_COLORS)]
        sax.plot(lons, lats, '-', color=color, linewidth=1.2,
                 alpha=0.8, label=f'节点{nid}')
        if len(track) > 1:
            sax.scatter(lons[0], lats[0], c=color, marker='o', s=30)
            sax.scatter(lons[-1], lats[-1], c=color, marker='s', s=30)
    sax.set_xlabel('经度(°)'); sax.set_ylabel('纬度(°)')
    sax.grid(True); sax.set_aspect('equal')
    sax.legend(fontsize=7)
    plt.tight_layout()
    plt.show()


def update_formation_cache(cmd: dict):
    """
    从编队命令中提取并缓存编队配置数据
    """
    global cmd_cache
    with viz_lock:
        if "formations" in cmd:
            cmd_cache["formations"] = cmd["formations"]
            print(f"[可视化] 已缓存 {len(cmd['formations'])} 个编队的初始配置")
            for fm in cmd["formations"]:
                fid = fm.get("formation_id", "?")
                ftype = fm.get("formation_type", "?")
                num = fm.get("num_uavs", "?")
                print(f"  编队{fid}: {FORMATION_TYPE_NAMES.get(ftype, '?')} "
                      f"({num}UAV, 航向{fm.get('init_heading', '?')}°)")

        cmd_cache["cmd_info"] = {
            "sim_type": cmd.get("sim_type", "未知"),
            "cmd": cmd.get("cmd", "未知"),
        }


def send_pipe_command(cmd: dict) -> bool:
    """
    纯同步发送：仅操作发送管道，同步写入+同步读取结果
    移除所有异步逻辑，修复数据类型错误
    """
    global hPipe_send
    if hPipe_send is None:
        print("[发送] 发送管道句柄未初始化，发送失败")
        return False

    try:
        # 1. 构造命令并转为字节串
        cmd_str = json.dumps(cmd, ensure_ascii=False) + "\n###END###\n"
        cmd_bytes = cmd_str.encode("utf-8")
        
        # 2. 同步写入（纯同步模式）
        bytes_written = win32file.WriteFile(hPipe_send, cmd_bytes)[0]
        print(f"[发送] 发送字节数：{len(cmd_bytes)}，实际写入：{bytes_written}")

        # 3. 同步读取计算结果（纯同步，适配memoryview类型）
        buffer_size = 4095 * 10000
        # 同步读取：返回 (错误码, memoryview对象)
        read_result = win32file.ReadFile(hPipe_send, buffer_size)
        result_mv = read_result[1]  # 获取memoryview对象
        # 核心修复：将memoryview转为bytes
        result_bytes = bytes(result_mv)
        bytes_read = len(result_bytes)
        print(f"[调试] 接收到的原始数据大小：{bytes_read}")
        
        # 校验读取结果
        if bytes_read == 0:
            print("[发送] 读取结果失败：无数据")
            return False

        # 4. 解析结果（修复decode错误）
        result_str = result_bytes.decode("utf-8", errors="ignore")  # 容错解码
        
        # 验证分隔符
        delimiter = "\n###END###\n"
        delimiter_pos = result_str.find(delimiter)
        
        if delimiter_pos == -1:
            print(f"[警告] 未找到 JSON 数据分隔符 {repr(delimiter)}")
            # 尝试直接解析整个字符串作为 JSON
            try:
                result_json = json.loads(result_str)
                print(f"[成功] 直接解析成功")
            except json.JSONDecodeError as e:
                print(f"[错误] JSON 解析失败：{e}")
                return False
        else:
            # 提取分隔符之前的 JSON 数据
            json_str = result_str[:delimiter_pos]
            try:
                result_json = json.loads(json_str)
            except json.JSONDecodeError as e:
                print(f"[错误] JSON 解析失败：{e}")
                return False
        
        # 将 JSON 结果输出到文件
        with open("message.json", "w", encoding="utf-8") as f:
            json.dump(result_json, f, ensure_ascii=False, indent=2)
        print("结果已保存到 message.json")

        return True

    except pywintypes.error as e:
        error_code = e.args[0]
        print(f"[发送] 管道异常，错误码：{error_code}，信息：{e.args[2]}")
        
        # 句柄失效重连
        if error_code in [109, 6]:  # 管道断开/句柄无效
            print("[发送] 发送管道句柄失效，尝试重连...")
            if reconnect_send_pipe():
                return send_pipe_command(cmd)
        return False
    except Exception as e:
        print(f"[发送] 未知异常：{e}")
        return False

def listen_pipe_continually():
    """
    纯同步监听：解析编队仿真数据并缓存到 formation_data 供可视化使用
    编队数据格式：{"formations": {"1": [{frame_id, nodes, formation_type}, ...], "2": [...]}}
    """
    global is_listening, hPipe_listen, formation_data
    if hPipe_listen is None:
        print("[监听] 监听管道句柄未初始化，退出")
        return

    cnt_result = 1
    first_data_logged = False
    print(f"[监听] 启动稳定监听（编队可视化模式）")

    while is_listening:
        try:
            buffer_size = 4095 * 10000
            read_result = win32file.ReadFile(hPipe_listen, buffer_size)
            result_mv = read_result[1]
            result_bytes = bytes(result_mv)
            bytes_read = len(result_bytes)

            if bytes_read == 0:
                time.sleep(0.001)
                continue

            result_str = result_bytes.decode("utf-8", errors="ignore")
            delimiter = "\n###END###\n"
            delimiter_pos = result_str.find(delimiter)
            timestamp = datetime.now().strftime("%Y%m%d_%H%M")
            filename = f"result_{timestamp}_+ {cnt_result}.json"
            cnt_result += 1

            json_str = result_str[:delimiter_pos] if delimiter_pos != -1 else result_str

            # 解析JSON
            result_json = None
            try:
                result_json = json.loads(json_str)
                with open(filename, "w", encoding="utf-8") as f:
                    json.dump(result_json, f, ensure_ascii=False, indent=2)
            except json.JSONDecodeError as e:
                print(f"[监听] JSON解析失败: {e}")
                print(f"[监听] 原始数据前200字符: {json_str[:200]}")
                continue
            except IOError as e:
                print(f"[监听] 文件写入失败: {e}")

            # ===== 首次收到数据：打印结构信息 =====
            if result_json is not None and not first_data_logged:
                first_data_logged = True
                if isinstance(result_json, dict):
                    keys = list(result_json.keys())
                    print(f"[监听] 首次数据：字典，字段={keys}")
                    if "formations" in result_json:
                        fms = result_json["formations"]
                        if isinstance(fms, dict):
                            for fid, frames in fms.items():
                                if isinstance(frames, list) and len(frames) > 0:
                                    f0 = frames[0]
                                    print(f"[监听]  编队{fid}: {len(frames)}帧, "
                                          f"首帧字段={list(f0.keys())}")
                                    nodes = f0.get("nodes", [])
                                    if nodes:
                                        print(f"[监听]  编队{fid} 首帧 {len(nodes)}个节点, "
                                              f"节点字段={list(nodes[0].keys())}")
                elif isinstance(result_json, list):
                    print(f"[监听] 首次数据：列表，长度={len(result_json)}")
                else:
                    print(f"[监听] 首次数据：类型={type(result_json).__name__}")

            # ===== 缓存编队轨迹数据 =====
            if result_json is not None:
                try:
                    with viz_lock:
                        # 编队格式：{"formations": {"1": [...], "2": [...]}}
                        if isinstance(result_json, dict) and "formations" in result_json:
                            fms = result_json["formations"]
                            if isinstance(fms, dict):
                                for fid_str, frames in fms.items():
                                    if not isinstance(frames, list):
                                        continue
                                    if fid_str not in formation_data:
                                        formation_data[fid_str] = {}
                                    cached_count = 0
                                    for frame in frames:
                                        if not isinstance(frame, dict):
                                            continue
                                        frame_id = frame.get("frame_id", 0)
                                        frame_id = int(frame_id) if isinstance(frame_id, (int, float, str)) else 0
                                        formation_data[fid_str][frame_id] = frame
                                        cached_count += 1
                                    if cached_count > 0:
                                        all_fids = sorted(formation_data[fid_str].keys())
                                        print(f"[监听] ✓ 编队{fid_str}: +{cached_count}帧 "
                                              f"(累计{len(formation_data[fid_str])}帧, "
                                              f"范围#{min(all_fids)}-#{max(all_fids)})")

                        # 兼容：列表格式
                        elif isinstance(result_json, list):
                            for item in result_json:
                                if not isinstance(item, dict):
                                    continue
                                # 如果有formations字段
                                if "formations" in item:
                                    fms = item["formations"]
                                    if isinstance(fms, dict):
                                        for fid_str, frames in fms.items():
                                            if fid_str not in formation_data:
                                                formation_data[fid_str] = {}
                                            for frame in frames:
                                                if isinstance(frame, dict):
                                                    fid_val = frame.get("frame_id", 0)
                                                    fid_val = int(fid_val) if isinstance(fid_val, (int, float, str)) else 0
                                                    formation_data[fid_str][fid_val] = frame
                                    continue
                                # 含frame_id的单个字典
                                fid_val = item.get("frame_id")
                                if fid_val is not None:
                                    fid_val = int(fid_val) if isinstance(fid_val, (int, float, str)) else 0
                                    formation_type = item.get("formation_type", 0)
                                    fid_str = str(formation_type) if formation_type else "0"
                                    if fid_str not in formation_data:
                                        formation_data[fid_str] = {}
                                    formation_data[fid_str][fid_val] = item

                        # 兼容：单个字典含frame_id
                        elif isinstance(result_json, dict) and "frame_id" in result_json:
                            fid_val = result_json.get("frame_id", 0)
                            fid_val = int(fid_val) if isinstance(fid_val, (int, float, str)) else 0
                            fid_str = "0"  # 默认编队ID
                            if fid_str not in formation_data:
                                formation_data[fid_str] = {}
                            formation_data[fid_str][fid_val] = result_json

                except Exception as cache_err:
                    print(f"[监听] 缓存异常: {cache_err}")
                    import traceback
                    traceback.print_exc()

        except pywintypes.error as e:
            err = e.args[0]
            if err == 109:
                print("[监听] 管道断开，重连中...")
                if reconnect_listen_pipe():
                    continue
                else:
                    break
            elif err == 232:
                time.sleep(0.001)
                continue
            else:
                print(f"[监听] 管道异常: 错误码={err}, "
                      f"信息={e.args[2] if len(e.args) > 2 else '未知'}")
                time.sleep(0.01)
                continue

        except Exception as outer_err:
            print(f"[监听] 未预期异常: {outer_err}")
            import traceback
            traceback.print_exc()
            time.sleep(0.01)
            continue

    print("[监听] 退出")

def create_pipe(pipe_name: str, is_listen_pipe: bool = False) -> pywintypes.HANDLE or None:
    """
    创建纯同步管道句柄（移除所有异步相关配置）
    :param pipe_name: 管道名称
    :param is_listen_pipe: 是否为监听管道
    :return: 成功返回句柄，失败返回None
    """
    # 同步模式权限配置
    if is_listen_pipe:
        # 监听管道：仅读
        desired_access = win32file.GENERIC_READ
    else:
        # 发送管道：读写
        desired_access = win32file.GENERIC_READ | win32file.GENERIC_WRITE
    
    pipe_handle = None
    for i in range(5):
        try:
            # 纯同步模式：移除FILE_FLAG_OVERLAPPED
            pipe_handle = win32file.CreateFile(
                pipe_name,
                desired_access,
                0,
                None,
                win32file.OPEN_EXISTING,
                0,  # 纯同步模式（关键）
                None
            )
            # 检查句柄是否有效
            if pipe_handle != win32file.INVALID_HANDLE_VALUE:
                break
        except pywintypes.error as e:
            error_code = e.args[0]
            if error_code == 231:  # 管道忙
                print(f"[初始化] 管道忙 {pipe_name}（{i+1}/5），等待1秒...")
                time.sleep(1)
            elif error_code == 5:  # 权限拒绝
                print(f"[初始化] 管道权限拒绝 {pipe_name}（{i+1}/5），检查服务端配置...")
                time.sleep(1)
            else:
                print(f"[初始化] 连接失败 {pipe_name}（{i+1}/5）：{e.args[2]}（错误码：{error_code}）")
                time.sleep(1)

    # 重试5次仍失败
    if pipe_handle is None or pipe_handle == win32file.INVALID_HANDLE_VALUE:
        print(f"[初始化] 管道创建失败 {pipe_name}，重试5次后退出")
        return None
    
    # 设置消息模式（同步模式也需要）
    try:
        win32pipe.SetNamedPipeHandleState(
            pipe_handle,
            win32pipe.PIPE_READMODE_MESSAGE,
            None,
            None
        )
    except pywintypes.error as e:
        print(f"[初始化] 设置管道模式失败 {pipe_name}：{e.args[2]}")
        win32file.CloseHandle(pipe_handle)
        return None
    
    print(f"[初始化] 管道句柄创建成功：{pipe_name}（{i+1}/5）")
    return pipe_handle

def init_both_pipes() -> bool:
    """初始化两个纯同步管道"""
    global hPipe_send, hPipe_listen
    
    # 1. 创建发送管道（双向）
    hPipe_send = create_pipe(PIPE_NAME_CLIENT_TO_SERVER, is_listen_pipe=False)
    if hPipe_send is None:
        print("[初始化] 发送管道创建失败")
        return False
    
    # 2. 创建监听管道（双向）
    hPipe_listen = create_pipe(PIPE_NAME_SERVER_TO_CLIENT, is_listen_pipe=False)
    if hPipe_listen is None:
        print("[初始化] 监听管道创建失败")
        # 关闭已创建的发送管道
        if hPipe_send is not None:
            win32file.CloseHandle(hPipe_send)
            hPipe_send = None
        return False
    
    return True

def reconnect_send_pipe() -> bool:
    """重连发送管道（纯同步）"""
    global hPipe_send
    if hPipe_send is not None:
        try:
            win32file.CloseHandle(hPipe_send)
        except:
            pass
        hPipe_send = None
    
    new_handle = create_pipe(PIPE_NAME_CLIENT_TO_SERVER, is_listen_pipe=False)
    if new_handle is not None:
        hPipe_send = new_handle
        return True
    return False

def reconnect_listen_pipe() -> bool:
    """重连监听管道"""
    global hPipe_listen
    if hPipe_listen is not None:
        try:
            win32file.CloseHandle(hPipe_listen)
        except:
            pass
        hPipe_listen = None

    # 监听管道必须传 True
    new_handle = create_pipe(PIPE_NAME_SERVER_TO_CLIENT, is_listen_pipe=True)
    if new_handle is not None:
        hPipe_listen = new_handle
        return True
    return False

def send_calc_command(cmd: dict) -> dict:
    """封装发送逻辑 + 缓存编队命令数据供可视化"""
    # 缓存命令中的编队配置数据
    update_formation_cache(cmd)
    send_success = send_pipe_command(cmd)
    if not send_success:
        return {"status": "error", "message": "发送/读取失败", "data": None}
    return {"status": "success", "message": "发送成功，结果已保存到message.json", "data": None}

def load_cmd_from_file(file_name: str) -> dict or None:
    """加载命令文件（逻辑不变）"""
    try:
        if not os.path.exists(file_name):
            print(f"错误：文件 {file_name} 不存在")
            return None
        with open(file_name, "r", encoding="utf-8") as f:
            cmd = json.load(f)
        if not isinstance(cmd, dict):
            print(f"错误：{file_name} 不是JSON字典")
            return None
        print(f"成功加载：{file_name}")
        return cmd
    except Exception as e:
        print(f"加载文件失败：{e}")
        return None

def main():
    global is_listening, hPipe_send, hPipe_listen
    exe_path = r"F:\Seven\build\bin\Debug\app.exe"

    # 初始化两个纯同步管道
    print("[初始化] 开始创建双管道连接（纯同步模式）...")
    if not init_both_pipes():
        print("[初始化] 双管道初始化失败，退出")
        return

    # 启动监听线程（纯同步）
    listen_thread = threading.Thread(target=listen_pipe_continually, daemon=True)
    listen_thread.start()
    print("监听线程已启动（纯同步模式，监听ServerToClientPipe）")

    # 启动C++程序（可选）
    # proc = subprocess.Popen([exe_path], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    # print(f"C++程序启动，PID：{proc.pid}")
    time.sleep(0.5)  # 短等待

    """交互式主逻辑"""
    print("仿真平台启动（纯同步管道模式）...")
    print("\n===== 命令输入 =====")
    print("11-15：编队命令 | plot：静态分析 | config：初始配置 | exit：退出")
    print("speed <ms>：调整刷新速度 | status：状态")
    print("====================\n")

    # ====== 自动启动编队实时监控窗口 ======
    _viewer_timer = launch_formation_viewer(refresh_ms=200)
    print("[系统] 编队实时监控窗口已自动启动！发送编队命令后自动显示数据。\n")

    try:
        while True:
            user_input = input(">> 输入命令/数字：").strip()

            if user_input.lower() in ['exit', 'quit', 'q']:
                print("退出程序...")
                break

            # ===================== 可视化命令 =====================
            if user_input.lower() == 'plot':
                if not formation_data:
                    print("\n暂无编队数据！请先发送编队命令(11-15)等待监听数据...")
                    continue

                print(f"\n可用编队ID：{list(formation_data.keys())}")
                for fid, frames in formation_data.items():
                    sorted_fr = sorted(frames.items(), key=lambda x: x[0])
                    fids = [f[0] for f in sorted_fr]
                    num_uavs = 0
                    if sorted_fr:
                        nodes = sorted_fr[0][1].get("nodes", [])
                        num_uavs = len(nodes)
                    print(f"  编队 {fid}: {len(sorted_fr)}帧, "
                          f"#{min(fids)}-#{max(fids)}, {num_uavs}架UAV")

                fid_input = input("输入编队ID（直接回车使用默认）：").strip()
                formation_id = int(fid_input) if fid_input else None
                visualize_formation_static(formation_id=formation_id)
                continue

            if user_input.lower() == 'config':
                visualize_formation_config()
                continue

            if user_input.lower().startswith('speed'):
                # 调整实时监控刷新速度
                parts = user_input.split()
                if len(parts) >= 2:
                    try:
                        new_ms = int(parts[1])
                        if new_ms < 20:
                            new_ms = 20
                        # 重启定时器
                        global fig
                        if fig and plt.fignum_exists(fig.number):
                            _viewer_timer.stop()
                            _viewer_timer.interval = new_ms
                            _viewer_timer.start()
                            print(f"刷新速度已调整为 {new_ms}ms/帧")
                    except ValueError:
                        print("用法: speed <毫秒数>  例: speed 100")
                else:
                    print(f"当前刷新速度: {_viewer_timer.interval}ms/帧")
                    print("用法: speed <毫秒数>  例: speed 100")
                continue

            if user_input.lower() == 'status':
                total_frames = sum(len(v) for v in formation_data.values())
                print(f"\n===== 当前状态 =====")
                print(f"监听状态: {'运行中' if is_listening else '已停止'}")
                print(f"发送管道: {'已连接' if hPipe_send else '未连接'}")
                print(f"监听管道: {'已连接' if hPipe_listen else '未连接'}")
                print(f"缓存编队数: {len(formation_data)}，总帧数: {total_frames}")
                for fid, frames in formation_data.items():
                    sorted_fr = sorted(frames.items(), key=lambda x: x[0])
                    if sorted_fr:
                        fids_list = [f[0] for f in sorted_fr]
                        print(f"  编队{fid}: {len(sorted_fr)}帧 "
                              f"(#{min(fids_list)}-#{max(fids_list)})")
                if cmd_cache.get("cmd_info"):
                    info = cmd_cache["cmd_info"]
                    print(f"上次命令: cmd={info.get('cmd')}, sim_type={info.get('sim_type')}")
                print(f"实时监控: 运行中 ({_viewer_timer.interval}ms刷新)")
                print("====================\n")
                continue

            # ===================== 原有命令处理 =====================
            if not user_input:
                print("命令不能为空")
                continue
            
            # 解析命令
            cmd = None
            if user_input in CMD_FILE_MAP:
                cmd = load_cmd_from_file(CMD_FILE_MAP[user_input])
                if cmd is None:
                    continue
            else:
                try:
                    cmd = json.loads(user_input)
                    if not isinstance(cmd, dict):
                        print("命令必须是JSON字典")
                        continue
                except json.JSONDecodeError as e:
                    print(f"JSON解析错误：{e}")
                    continue
            
            # 发送命令并计时
            print(f"[发送] 命令：{cmd}")
            start = time.time()
            result = send_calc_command(cmd)
            
            end = time.time()
            print(f"[耗时] {end-start:.3f} 秒 | [结果] {result['message']}\n")

            # ===================== 10秒后自动补发额外命令 =====================
            # def send_after_10s():
            #     print("[自动任务] 10 秒后将自动发送额外指令...")
            #     time.sleep(10)
                
            #     # ===================== 在这里写你要自动补发的指令 =====================
            #     extra_cmd = load_cmd_from_file(CMD_FILE_MAP["9"])  # 你可以改成任意JSON/任意指令
            #     # 例如：extra_cmd = load_cmd_from_file("cmd_json_test.json")
            #     # =====================================================================
                
            #     print(f"[自动发送] 10秒后补发指令：{extra_cmd}")
            #     send_calc_command(extra_cmd)
            #     print("[自动发送] 完成\n")

            # # 后台线程发送，不阻塞终端输入
            # threading.Thread(target=send_after_10s, daemon=True).start()

    except KeyboardInterrupt:
        print("\n用户中断程序")
    except Exception as e:
        print(f"程序异常：{e}")
    finally:
        # 停止监听线程
        is_listening = False
        listen_thread.join(timeout=2)
        print("监听线程已停止")
        
        # 关闭两个管道句柄
        if hPipe_send is not None:
            try:
                win32file.CloseHandle(hPipe_send)
                print("发送管道句柄已关闭")
            except:
                pass
        
        if hPipe_listen is not None:
            try:
                win32file.CloseHandle(hPipe_listen)
                print("监听管道句柄已关闭")
            except:
                pass
        
        # 终止C++程序（可选）
        # if 'proc' in locals() and proc.poll() is None:
        #     proc.terminate()
        #     print("C++程序已终止")

    print("程序退出")

if __name__ == "__main__":
    main()