# Growatt Cloud Plus

Home Assistant 集成，支持 Growatt 云端和本地 Modbus TCP。云端方式使用 Growatt API Token 或 ShinePhone 用户名和密码，逆变器通过现有采集器上传数据。本地方式直接读局域网采集器或网关。

## 安装

需要 Home Assistant 2025.12 或更新版本。

<!-- ha-marketplace:exclude-start -->
- **应用市场 / HACS**：[在 Home Assistant 中添加 Growatt Cloud Plus](https://my.home-assistant.io/redirect/hacs_repository/?owner=VickChenZW&repository=ha-growatt-cloud-plus&category=integration)。也可以在「设置 → 应用市场 → 通过链接添加」输入 `VickChenZW/ha-growatt-cloud-plus`，类别选「集成」。国内访问 GitHub 不稳定时，可在应用市场的「下载源」里选择非官方中国中继。旧版 HA 可在 HACS 的「自定义存储库」中添加同一仓库。安装后按 HA 提示重启。
- **手动**：下载仓库 ZIP，将 `custom_components/growatt_cloud_plus` 整个目录复制到 HA 配置目录下的 `custom_components/`，再重启 HA。
<!-- ha-marketplace:exclude-end -->

在「设置 → 设备与服务 → 添加集成」搜索 **Growatt Cloud Plus**。中国区选 `china`，然后输入 API Token 或 ShinePhone 登录凭据并选择电站。使用已验证的 MOD 15KTL3-X2(Pro) 建议选 Token。密码方式受 Growatt 账号、区域、设备接口与登录限额影响。

0.2.2 起使用 Home Assistant 自带的 HTTP 客户端。打开配置向导和登录表单时无需下载 Python 软件包。提交登录信息后，集成才会连接所选区域的 Growatt 服务器。

若中国区 API 返回 `10012`（访问太频繁），请停止重复提交，等待至少 5 分钟再试。多套 HA 或其他客户端查询同一电站时，先暂停其中一套轮询，再单独验证另一套。0.2.3 起不会把这个返回码显示为凭据错误。

## 本地 Modbus TCP

从 0.3.0 起，在「添加集成 → Growatt Cloud Plus」选择 **本地 Modbus TCP**。输入采集器或网关的局域网 IP，端口默认 `502`，Unit ID 默认 `1`。ShineWiFi-X 请选择 **ShineWiFi-X / ShineLan**，初始轮询间隔 120 秒；专用 Modbus TCP → RTU 网关初始为 60 秒。采集器必须开放局域网 Modbus TCP 服务，支持 Modbus TCP 报文的网关才可直接使用。建议白天逆变器工作时配置。

当前本地读取采用 **MOD TL3-X 并网系列**寄存器表，面向 MOD TL3-X / X2(Pro)，用模拟设备验证，具体型号与固件仍需实机验证。本地读取只用 FC04 读输入寄存器，包括 PV1–PV3 的电压、电流、功率，三相交流、今日发电量和累计发电量。打开能源仪表盘时，如果同时保留了同一台逆变器的云端实体和本地实体，只选择其中一个 **Total generation**，免得重复统计。卡片若检测到多台设备，使用 `inverter` 指定本地设备的交流输出功率实体。

本地模式的寄存器地址、缩放规则和连接时序参考了 [0xAHA/Growatt_ModbusTCP 原始代码](https://github.com/0xAHA/Growatt_ModbusTCP/blob/2146f5b0fc3ff78bc4cb9f58823724d40f9f0772/custom_components/growatt_modbus/profiles/mod.py)及其[网关实测文档](https://0xaha.github.io/Growatt_ModbusTCP/troubleshooting/rs485-gateways/)。感谢 0xAHA 和项目贡献者。原项目采用 MIT 许可证，版权及许可文本随组件保存在 [LICENSE.Growatt_ModbusTCP](custom_components/growatt_cloud_plus/LICENSE.Growatt_ModbusTCP)。

从 Growatt Cloud Plus 0.2.1 起，已安装的集成附带本地品牌图片。Home Assistant 2026.3 及以上版本可在「设备与服务」读取这些图片。HACS 自己的列表可能仍显示占位图。

## 数据与能源仪表盘

| 数据 | 可用实体 |
| --- | --- |
| 光伏 | PV1–PV3 的电压、电流、功率，云端有返回时还提供每日和累计电量 |
| 扩展光伏 | 云端返回的 PV4–PV10 及组串字段默认停用，可逐个启用 |
| 交流 | 总功率、R/S/T 相电压、电流和功率、线电压、频率 |
| 电量 | 电站今日、本月、本年和累计发电量，以及逆变器今日和累计发电量 |
| 诊断 | 温度、直流母线电压、运行状态、故障与告警、采样时间 |

在「能源 → 设置 → 太阳能发电」选择**电站设备**的 **Total generation**（`kWh`，`total_increasing`）。也可以选择逆变器的 **Total generation**。同一个电站只选一种来源，以免重复计量。默认每 5 分钟轮询一次。累计电量下降时暂时保留上一次有效值，并在实体属性标明原始读数。更换电站或重置电表后，若累计值从零重新开始，应为新电表使用新的能源统计实体。

Token 支持常规逆变器接口（已用中国区 MOD 15KTL3-X2(Pro) 验证云端响应），另有 MIN/TLX 和 SPH/MIX 的设备路由。字段取决于设备实际返回的数据。密码登录及其他型号有模拟验证或代码覆盖，实际设备兼容性需进一步验证。设备上传频率决定数据延迟。

## 光伏仪表盘卡片

卡片显示当前交流输出、光伏输入、发电量、PV1–PV3 和三相数据。功率图可切换最近 **24 小时**或 **7 天**，点击图例可显示或隐藏交流输出和各路 PV 曲线。历史由 Home Assistant Recorder 提供，安装前的历史只有在对应实体已经记录过时才会显示。

1. 更新到 0.2.0 或以上版本并重启 Home Assistant。
2. 在 HA 的「设置 → 仪表盘 → 右上角菜单 → 资源」添加 `/growatt_cloud_plus/growatt-solar-card.js?v=0.3.0`，类型选 **JavaScript 模块**。如果资源菜单没有显示，在个人资料中打开高级模式。
3. 编辑仪表盘，添加 **Growatt 光伏卡片**。也可以添加手动卡片并粘贴下面的 YAML。

如果你之前把卡片 JS 单独放进 HA 的 `www` 目录，请把仪表盘资源从 `/local/growatt-solar-card.js` 切换到第 2 步的组件内置地址。之后市场更新组件时，会一起更新内置卡片文件。

```yaml
type: custom:growatt-solar-card
title: 光伏发电
```

从 0.2.4 起，可在卡片 YAML 中添加 `price_per_kwh: 0.5` 和 `currency: CNY` 显示发电金额估算。把示例电价改成自己的每度电价格。卡片按今日、本月、本年、累计发电量分别估算，缺失电量时显示横线。上网结算应在 HA 能源仪表盘按实际上网电量和补偿电价配置。

卡片会自动发现单台逆变器。多台逆变器时，在卡片配置里加 `inverter: sensor.你的逆变器_ac_power`，填入该逆变器的实际交流输出实体 ID。若要指定单个读数，可在 `entities:` 下配置 `pv1_voltage`、`pv1_current`、`pv1_power` 或 `plant_total_energy` 等字段与实体 ID 的映射。

参考 [Home Assistant Growatt](https://github.com/home-assistant/core/tree/dev/homeassistant/components/growatt_server) 的云端配置和 [Growatt_ModbusTCP](https://github.com/0xAHA/Growatt_ModbusTCP) 的 PV、三相和能源实体组织方式。
