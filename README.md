# Optodrum Monitor

这是一个面向 Windows 的小型安全监控工具。它不占用摄像头，而是用 `mss` 截取 Optodrum 窗口中的实时画面，通过黄色 Body 点和其附近的深色身体轮廓双重确认小鼠是否仍在圆台上。小鼠持续离台时，程序可以安全地激活 Optodrum 并按一次空格暂停；小鼠被放回中央、手离开且画面稳定后，可以倒计时并按一次空格继续。

> **正式实验前必须先保持 `dry_run=true` 完整测试。默认配置就是 dry-run；此模式绝不会发送空格。**

## 系统要求

- Windows 10/11，64 位 Python 3.10 或更高版本；
- Optodrum 已经打开，并已进入实时小鼠画面；
- Optodrum/Stimulus 控制窗口已打开；首次启动可直接从可见应用列表中选择，不要求固定窗口标题；
- 建议显示缩放、显示器排列和 Optodrum 窗口位置在实验期间保持不变。

## 安装

1. 安装 Python 3.10+，安装时勾选 **Add Python to PATH**。
2. 双击 `install_dependencies.bat`。
3. 看到 `[OK] Dependencies installed successfully.` 后按任意键关闭。

安装脚本会优先使用 Windows 的 `py` 启动器，找不到时再尝试 `python`。依赖包括 OpenCV、NumPy、mss、PyAutoGUI、PyGetWindow 和 pywin32。

### 实验电脑没有网络

项目现在已经附带完整的 **Windows x64 / Python 3.11** 离线安装包，包括 Python 3.11.9 官方安装程序和全部依赖 wheel。普通 Intel/AMD 64 位 Windows 不需要联网：

1. 将整个项目文件夹复制到离线 Windows，必须保留 `offline_python` 和 `wheels` 文件夹；
2. 双击 `setup_offline_windows.bat`；
3. 脚本先验证全部安装文件的 SHA-256，然后在需要时安装 Python 3.11.9；
4. 脚本只从本地 `wheels` 安装依赖，不访问互联网；
5. 看到 `[OK] Offline setup completed successfully.` 后，双击 `start_monitor.bat`。

这套预制包不适用于 Windows ARM64 或 32 位 Windows。脚本不会覆盖其他 Python 版本；启动程序会固定优先选择 Python 3.11，防止电脑上多个 Python 相互干扰。

如果以后需要从头重新制作离线依赖，也可在另一台联网 Windows 上安装与实验电脑相同小版本、相同 64 位架构的 Python，然后：

1. 把本项目复制到联网电脑；
2. 双击 `prepare_offline_dependencies.bat`，等待生成 `wheels` 文件夹；
3. 将包含 `wheels` 的整个项目文件夹复制到离线实验电脑；
4. 在离线电脑双击 `install_dependencies_offline.bat`；
5. 安装完成后双击 `start_monitor.bat`。

离线安装脚本使用 `--no-index`，不会尝试访问互联网。自行重制时，两台 Windows 电脑最好使用完全相同的 Python 版本，例如都为 Python 3.11.x；否则 OpenCV、NumPy、pywin32 等二进制 wheel 可能不兼容。

## 首次启动和 ROI 框选

1. 打开 Optodrum，进入俯视小鼠和圆形落脚平台的实时画面。
2. 双击 `start_monitor.bat`。
3. 首次运行会显示整个虚拟桌面，即所有显示器拼成的桌面截图。
4. 鼠标只框住实时画面中的圆形平台，尽量让圆形平台内接于选择矩形，不要包含图例或控制按钮。
5. 按 Enter 或空格确认；按 Esc 取消启动。
6. 程序随后显示可见应用窗口列表，点击 Optodrum 的实际控制窗口（常见标题为 `Optodrum` 或 `Stimulus`）。
7. 程序把 ROI 矩形中心作为圆心、短边的一半作为半径，再按 `platform_inner_scale` 向内缩，避免彩色 ROI 边线和外围条纹。

ROI、完整显示器布局和主要显示器编号会保存到 `config.json`。下次显示器布局和分辨率没有变化时会自动复用。若布局发生变化，程序会要求重新框选。运行期间按 F9 也可重新框选。

## 首次 dry-run 测试流程

1. 确认调试窗口显示 `dry-run=ON (NO KEY)`。不要先关闭 dry-run。
2. 按 F7，确认选中的 Optodrum/Stimulus 窗口被切换到前台；F7 只测试焦点，绝不发送空格。若选错，按 F6 重新选择。
3. 小鼠在平台上时观察黄色 Body 点是否被绿色圆圈标记，并确认 `dark_area` 高于 `minimum_mouse_dark_area`。
4. 让黄色标记短暂遮挡或闪烁，确认少于 `body_marker_grace_seconds` 的丢失不会触发暂停。
5. 模拟小鼠离台，保持超过 `missing_delay_seconds`。日志和界面应显示 `DRY-RUN: would press Space`，但 Optodrum 不应收到按键。
6. 将小鼠放在平台边缘，确认不进入恢复倒计时。
7. 将小鼠放回中央，同时让手继续在画面内移动，确认 `large_motion=True` 且不恢复。
8. 手离开后，让 Body 点和深色身体在中央稳定 `return_stable_seconds`，确认听到三声倒计时，并只出现一次 “would resume”。
9. 在倒计时中再次移走小鼠，确认倒计时取消。
10. 测试完成后查看 `logs/monitor_YYYYMMDD.csv`。

## 开启真实自动控制

首次校准和 dry-run 验证成功后：

1. 按 F10 把 dry-run 切换为关闭。为防止模式切换时误恢复，程序会自动解除监控武装。
2. 确保 Optodrum 此刻确实处于运行状态，按 **Ctrl+F8** 同步程序认知。
3. 按 F8 重新启用监控。
4. 调试窗口必须显示 `OPTODRUM: RUNNING`、`dry-run=OFF (LIVE CONTROL)` 和 `auto-pause=True`。
5. 自动恢复默认开启；F11 可随时关闭或重新开启。
6. 按 S 保存当前设置；也可直接在 `config.json` 中设置 `dry_run`、`auto_pause`、`auto_resume`。

如果保存为真实控制模式后重新启动，程序不会在未知状态下自行假设 Optodrum 正在运行。请先按 Ctrl+F8 明确同步，再按 F8 武装。

真实按键前，程序优先按已选择窗口的进程名、标题和窗口类重新定位目标，然后恢复最小化窗口，通过 Windows 输入线程附加和多轮前台激活进行切换。只有前台句柄与所选目标完全一致才发送空格。任何一步失败都不按键，而是解除监控武装并写入日志。

## 状态机

程序不是在检测结果变化时直接反复按键，而是经过以下状态：

- `DISARMED`：只检测，不允许自动控制；
- `MONITORING`：正常监测；
- `MISSING_PENDING`：小鼠疑似离台，等待连续缺失时间达到阈值；
- `PAUSED_BY_MONITOR`：只有程序自己的暂停操作成功后才能进入，并获得一次“暂停所有权”；
- `RETURN_PENDING`：Body 点在中央、附近深色身体足够大且没有大面积运动，连续稳定计时；
- `RESUME_COUNTDOWN`：三声倒计时，任一恢复条件失效就取消；
- `COOLDOWN`：恢复后暂不判断离台，防止立刻重复触发。

自动恢复同时要求：当前暂停由本程序触发、程序认定 Optodrum 处于暂停状态、未超过恢复等待超时。用户手动暂停不会获得“暂停所有权”，因此不会自动恢复。程序还会在 Windows 上监视 Optodrum 位于前台时的外部空格操作；发现外部空格就清除所有权并解除武装，要求人工同步后再启用。

## 检测原理

1. 在圆台内部 HSV 阈值寻找黄色像素，经过开闭运算后按面积、宽高比和圆度筛选 Body 点。
2. 在 Body 点周围寻找深色连通轮廓；只有面积达到 `minimum_mouse_dark_area` 才确认是小鼠，降低黄色污点误判。
3. Body 点暂时消失时，只有刚刚确认过 Body 点且仍有较大深色轮廓，才在很短的 grace 时间内保持“在台”判断。尾巴没有黄色 Body 点，因此不会长期维持在台状态。
4. 恢复时必须有真实 Body 点，不能仅靠备用深色轮廓。
5. 帧差运动检测会忽略 Body 点附近的小范围变化，只把外围的大面积、高幅度变化视为手或其他物体。

## 校准

按 C 进入校准模式。程序会解除监控武装，并显示预览、黄色掩膜、深色掩膜和调节条：

- 黄色 H/S/V 上下限；
- 深色灰度阈值；
- 黄色 Body 点最小/最大面积；
- 深色身体最小面积；
- 中央区域比例；
- 大面积运动面积阈值。

移动调节条时结果实时更新。按 S 保存并退出校准；按 Esc 放弃本次修改。校准结束后需按 F8 重新启用监控。

### 常用调参建议

- **检测不到黄色 Body 点**：先看黄色掩膜；适当放宽 `yellow_hsv_lower` / `yellow_hsv_upper`，再确认点面积落在黄色最小/最大面积之间。不同显示器色彩配置会改变 HSV。
- **平台黑色污点造成误判**：提高 `minimum_mouse_dark_area`，缩小黄色面积范围，或提高 `yellow_marker_min_circularity`。备用深色判断只在刚检测到可靠 Body 点后的短时间内有效。
- **小鼠存在但 `dark_area` 太小**：提高 `dark_gray_threshold` 或降低 `minimum_mouse_dark_area`；注意阈值过宽会把阴影也算作身体。
- **手还没离开就开始恢复**：降低 `motion_threshold`，或降低 `large_motion_area`，使运动检测更敏感。不要把运动阈值调到连小鼠自身活动也持续触发的程度。
- **小鼠活动导致总是不恢复**：适当提高 `large_motion_area`，但仍需用手进入画面验证阻断能力。
- **屏幕分辨率改变**：面积阈值不会自动缩放，必须重新框选并校准黄色点和深色身体面积。

## 快捷键

| 快捷键 | 功能 |
|---|---|
| F6 | 从当前可见应用列表重新选择控制窗口；完成后需重新武装 |
| F7 | 只测试切换到所选窗口，不发送空格 |
| F8 | 启用/停用监控 |
| F9 | 重新框选 ROI；完成后需重新按 F8 |
| F10 | 切换 dry-run；切换后自动解除武装 |
| F11 | 开关自动恢复 |
| F12 | 紧急关闭自动暂停和自动恢复，只保留检测 |
| Ctrl+F8 | 声明 Optodrum 当前正在运行 |
| Ctrl+F9 | 声明 Optodrum 当前已经暂停，并解除武装 |
| C | 进入校准模式 |
| S | 保存当前配置 |
| Q / Esc | 安全退出 |

F6～F12 和同步组合键使用 Windows 全局按键状态，因此调试窗口不必位于前台。C、S、Q、Esc 需要调试窗口获得焦点。

## 完全关闭自动按键

最快方式是按 F12。它会立即把 `auto_pause` 和 `auto_resume` 都设为 `false`，清除暂停所有权并进入 `DISARMED`。按 S 可把这一状态保存。也可以保持 `dry_run=true`；dry-run 的控制函数在窗口搜索和按键逻辑之前返回，因此不会发送空格。

## 日志

日志位于 `logs/monitor_YYYYMMDD.csv`。程序每秒写一次摘要，并在状态变化、暂停/恢复尝试、快捷键、外部空格、校准、启动和退出时立即写事件。字段包含时间、状态、Body 点、坐标、黄色面积、深色面积、运动、暂停/恢复结果、dry-run 和错误原因。

## 多显示器说明

首次 ROI 画面是 Windows 虚拟桌面，可能包含负坐标的左侧或上方显示器。程序保存全局坐标和每台显示器的几何信息。调整显示器顺序、分辨率、缩放造成应用画面位置改变后，应按 F9 重选；若启动时检测到布局不同，也会强制重选。框选窗口为了适应超宽桌面可能会缩放显示，保存时会还原为原始像素坐标。

## 常见问题

### 找不到 Optodrum 窗口

确认 Optodrum 已启动并显示控制/Stimulus 窗口，按 F6，在可见应用列表中直接点击目标行，再按 F7 测试。程序会保存目标进程名、标题和窗口类；标题之后轻微变化时仍优先寻找同一进程。找不到或无法确认前台时，程序宁可不操作，并进入 `DISARMED`。

### 用户手动按过空格后状态不一致

程序会尽量检测 Optodrum 前台时的外部空格并解除武装，但第三方软件的真实运行/暂停状态无法通过窗口标题可靠读取。任何手动操作后都应按 Ctrl+F8 或 Ctrl+F9明确同步，再决定是否按 F8 重新启用。这是自动恢复的安全前提。

### 超过 30 秒没有自动恢复

这是 `auto_resume_timeout_seconds` 安全超时。程序保持暂停，只提示一次，并停止自动恢复。确认小鼠和 Optodrum 状态后，人工恢复实验，再按 Ctrl+F8 和 F8 重新开始监控。

### 双击后立即报缺少模块

重新运行 `install_dependencies.bat`。若电脑有多个 Python，分别执行 `py -3 --version` 和 `py -3 -m pip list`，确认依赖装在启动脚本使用的解释器中。

### 如何验证语法和状态机

在项目目录打开命令提示符：

```bat
py -3 -m py_compile monitor.py tests\test_state_machine.py
py -3 -m unittest discover -s tests -v
```

测试不会激活任何窗口，也不会发送真实空格。

## 仍需按真实画面校准的参数

默认值只能作为起点。以下参数受显示器色彩、Optodrum 视频尺寸、曝光、平台材质和鼠体大小影响，正式实验前必须人工确认：

- `yellow_hsv_lower`、`yellow_hsv_upper`；
- `yellow_marker_min_area`、`yellow_marker_max_area`、`yellow_marker_min_circularity`；
- `dark_gray_threshold`、`minimum_mouse_dark_area`、`body_search_radius_ratio`；
- `motion_threshold`、`large_motion_area`；
- `platform_inner_scale`、`center_zone_ratio`；
- `missing_delay_seconds`、`return_stable_seconds` 和恢复倒计时/冷却时间。

自动控制无法替代实验人员监督。首次实机测试时应随时准备按 F12，并确认失败情况下实验保持安全暂停。
