# 海克智动 HK-B6A · OpenWrt LuCI 插件

在仪器流量经过的 OpenWrt 路由器上读取 HK-B6A 联网上报，通过 MQTT Discovery 把 **PM2.5、CO₂、甲醛、TVOC、温度和湿度** 接入 Home Assistant。路由器独立运行，无需保持电脑或「V空气」客户端在线。

[下载安装包](https://github.com/Mirer-1352/luci-app-hkzd/releases/latest) · [构建和测试](https://github.com/Mirer-1352/luci-app-hkzd/actions/workflows/build.yml) · [HA MQTT 传感器文档](https://www.home-assistant.io/integrations/sensor.mqtt/)

![LuCI 中的运行状态和监测仪设置](docs/desktop.png)

上图来自 OpenWrt 虚拟机，使用模拟网络地址和合成读数。[查看手机布局](docs/mobile.png)

## 适用条件

- 当前支持一台路由器转发一台 HK-B6A。仅在自己管理且获授权的网络上使用。插件不登录厂商账号，不修改仪器通信，也不保存原始报文。
- 仪器需要保持联网采样并发送已知的 IPv4 TCP 上报。路由器须能在以太网或网桥接口上看到其源 MAC。普通同网段旁路设备可能看不到单播流量。
- Home Assistant 需要配置 [MQTT 集成](https://www.home-assistant.io/integrations/mqtt/) 并启用自动发现。路由器应能访问同一台 MQTT 服务器，建议给插件单独创建可发布发现主题和状态主题的登录。
- 需要现代 JavaScript 版 LuCI、procd 和足够的存储空间。安装包不含 Python 解释器，包管理器会从固件软件源安装所需模块。插件代码与 CPU 架构无关，系统依赖需与设备架构和固件版本匹配。

## 安装

从 [Releases](https://github.com/Mirer-1352/luci-app-hkzd/releases) 下载与路由器包管理器匹配的文件，使用同一发布页的 `SHA256SUMS` 校验。可以用 LuCI 的软件包管理页面更新列表并上传软件包。如果页面不支持本地包或提示签名问题，将文件传到路由器的 `/tmp`，按实际包管理器选择一组命令。在该目录仅保留本次要安装的一个同名插件包。

**OpenWrt 24.10 / opkg**

```sh
opkg update
opkg install /tmp/luci-app-hkzd_*.ipk
```

**OpenWrt 25.12 / apk**

```sh
apk update
apk add --allow-untrusted /tmp/luci-app-hkzd-*.apk
```

本地 APK 没有 OpenWrt 官方仓库签名。请先比对 SHA-256，以上参数仅用于这次安装。安装后重新登录 LuCI，打开 **服务 → 海克智动**。新安装默认停用，安装包中没有现场设备信息或账号。

## 配置与验证

1. 在「监测仪」选取仪器流量经过的接口，通常是 `br-lan`。核对仪器标签并选择或输入 MAC。IPv4 留空时自动适应 DHCP 地址变化，指定后会同时检查 MAC 和 IPv4。
2. 在「MQTT 服务器」填写服务器地址、端口和专用登录。明文 MQTT 默认端口为 1883，建议仅在可信局域网或加密隧道内使用。启用 TLS 时请填写与证书匹配的主机名，按服务器配置修改端口，通常为 8883。插件校验证书链和主机名。
3. 「Home Assistant」可自定义设备名称、发现前缀和失效时间。默认前缀为 `homeassistant`，连续 180 秒没有新状态时传感器将显示不可用。
4. 勾选「启用转发」，点击「保存并应用」。状态区每 5 秒刷新。首次收到有效上报后才会连接 MQTT，显示「已确认」表示服务器返回了发布确认。请继续在 HA 的 **设置 → 设备与服务 → MQTT** 中核对六项读数。
5. 停用时取消勾选并保存应用。保留 HA 实体和发现配置，超时后读数变为不可用。

使用 HTTPS 管理 LuCI。账号和密码保存在路由器本地 `/etc/config/hkzd`，文件权限为 `0600`。密码框仅遮挡显示，具有该插件 UCI 读取权限的管理员及持有配置备份的人可读取凭据。请保护备份，勿将完整配置、真实地址、密码或抓包提交到 Issue。

## 从旧版脚本迁移

新服务名为 `hkzd`，不会读取或覆盖旧服务 `hkzd-b6a` 的配置。可以先安装插件并填写设置，保持停用。切换时在路由器终端执行以下命令，随后在 LuCI 启用插件。

```sh
/etc/init.d/hkzd-b6a stop
/etc/init.d/hkzd-b6a disable
```

使用原仪器 MAC、相同的 MQTT 服务器及发现前缀，会沿用原有设备标识、实体唯一 ID 和状态主题。请勿同时运行两个转发进程，否则相同 MQTT 客户端 ID 可能导致反复掉线。需要回退时先在 LuCI 停用插件，再对旧服务执行 `enable` 和 `start`。

## 工作原理

- Linux 数据包套接字使用内核过滤器，仅向采集程序递交匹配源 MAC、可选源 IPv4 和 TCP 目的端口 11112 的流量。解析器还会检查 C5 记录中的 MAC，拼接连续 TCP 分段，忽略重传、非法数值和损坏记录。
- 以去掉分隔符的小写 MAC 为 `<mac>`。发现主题为 `<前缀>/sensor/hkzd_b6a_<mac>/<指标>/config`，状态主题为 `hkzd/b6a/<mac>/state`。MQTT 3.1.1 使用 QoS 1，保留六条发现配置，实时状态不保留。重连会重新发布发现配置。离线期间不积压历史读数。
- 本地状态文件 `/tmp/run/hkzd/status.json` 仅保存在内存文件系统，包含当前进程号、最近读数、相对开机时间和诊断状态。更换仪器或修改前缀不会自动删除旧的 MQTT 保留消息。
- 只适用于已观察到的 HK-B6A 协议。其他型号、固件改用加密传输、非以太网链路、IP 分片或报文乱序都可能导致无数据。读数直接来自设备，插件不作校准。

## 排查

| 现象 | 建议检查 |
| --- | --- |
| 没有菜单 | 确认安装成功并重新登录 LuCI，必要时执行 `/etc/init.d/rpcd reload` |
| 服务未运行 | 检查勾选状态、`/etc/init.d/hkzd status` 和 `logread -e hkzd`。如曾手动禁用启动脚本，执行 `/etc/init.d/hkzd enable` 和 `/etc/init.d/hkzd start` |
| 接口异常或等待上报 | 确认传感器在线、MAC 正确、接口是其流量经过的 LAN 网桥。尝试取消 IPv4 限定。检查 VLAN、硬件加速或流量卸载是否使软件看不到报文 |
| 有读数但 MQTT 重试 | 核对服务器可达性、账号权限、TLS、路由器时间和旧转发进程 |
| 已确认但 HA 没有设备 | 核对服务器和发现前缀，检查主题发布与订阅权限，确认 HA 启用了自动发现 |

## 构建与测试

在 GitHub Actions 中运行 **Package and test**，或在 Linux x86_64 主机执行 `bash tests/build.sh 24.10` / `bash tests/build.sh 25.12`。脚本校验官方 SDK 摘要并生成 `dist/` 下的安装包。也可以把本仓库放到 OpenWrt 源码的 `package/luci-app-hkzd`，准备好 LuCI 和 packages feeds 后编译 `package/luci-app-hkzd/compile`。

```sh
python3 -B -m unittest discover -s tests -v
node --test tests/view.test.js
```

自动化测试使用合成数据。将 `VM_TEST=1` 传给构建脚本可在 QEMU 临时虚拟机中测试完整安装、LuCI 保存、手机布局、报文解析、Mosquitto 发布、停用和系统重启后的转发恢复。所需依赖见 [构建流程](.github/workflows/build.yml)。虚拟机验证不能覆盖所有 CPU、设备固件及现场网络。
