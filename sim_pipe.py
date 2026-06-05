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
    global is_listening, hPipe_listen
    if hPipe_listen is None:
        print("[监听] 监听管道句柄未初始化，退出")
        return

    cnt_result = 1
    print(f"[监听] 启动稳定监听")

    while is_listening:
        try:
            # 超时 10ms，不卡输入，不丢数据
            buffer_size = 4095 * 10000
            read_result = win32file.ReadFile(hPipe_listen, buffer_size)
            result_mv = read_result[1]
            result_bytes = bytes(result_mv)
            bytes_read = len(result_bytes)

            if bytes_read == 0:
                time.sleep(0.001)
                continue

            # 解析逻辑完全不变
            result_str = result_bytes.decode("utf-8", errors="ignore")
            delimiter = "\n###END###\n"
            delimiter_pos = result_str.find(delimiter)
            timestamp = datetime.now().strftime("%Y%m%d_%H%M")
            filename = f"result_{timestamp}_+ {cnt_result}.json"
            cnt_result += 1

            if delimiter_pos != -1:
                json_str = result_str[:delimiter_pos]
                try:
                    result_json = json.loads(json_str)
                    with open(filename, "w", encoding="utf-8") as f:
                        json.dump(result_json, f, ensure_ascii=False, indent=2)
                except:
                    pass
            else:
                try:
                    result_json = json.loads(result_str)
                    with open(filename, "w", encoding="utf-8") as f:
                        json.dump(result_json, f, ensure_ascii=False, indent=2)
                except:
                    pass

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
    """封装发送逻辑"""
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
    print("1-4：加载预设命令 | 输入JSON：自定义命令 | exit：退出")
    print("====================\n")
    
    try:
        while True:
            user_input = input(">> 输入命令/数字：").strip()
            
            if user_input.lower() in ['exit', 'quit', 'q']:
                print("退出程序...")
                break
            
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