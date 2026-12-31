# 小纸鹤 · papercrane

小纸鹤是一个运行在飞牛 fnOS 上的**本地优先日历待办与定时提醒**应用：事项数据、提醒配置与推送凭据全部保存在自己的 NAS 上，不经过任何第三方中转服务；支持飞牛账号免登录与本地账号多用户独立空间。

> 当前版本：v0.0.33。上架后可在飞牛应用中心搜索「小纸鹤」安装。

## 主要功能

- **日历**：月 / 周 / 日 / 日程四视图，公历与农历（含闰月）、二十四节气、法定节假日与调休
- **事项提醒**：一次性或按天 / 周 / 月 / 年灵活重复，支持每月第几个周几、农历每年；未来 3 次提醒实时预览；一句话快速添加（如「每周二早上 9 点提醒我浇花，提前 10 分钟」）
- **多渠道推送**：飞书、钉钉、通用 Webhook、邮件（SMTP）与自定义推送模板；失败自动重试，飞书 / 钉钉限流自动延后重发；离线期间到期的事项在恢复后补发并汇总
- **贴心细节**：生日 / 纪念日倒计时与随机温馨短语、每日温馨文案、日子胶囊、未来寄语
- **数据与安全**：多用户独立空间、本地会话与 CSRF 校验、备份与还原（JSON 快照 / 导出）、卸载时可选保留或彻底删除数据

## 安装

- **应用中心**：上架后可在飞牛应用中心搜索「小纸鹤」安装。
- **安装包**：签名版 `.fpk` 见 [Releases](https://github.com/yabahubigmonster/papercrane-fnos/releases)（当前 [v0.0.33](https://github.com/yabahubigmonster/papercrane-fnos/releases/tag/v0.0.33)，x86，fnOS ≥ 1.1.3100）。

## 运行环境

- 飞牛 fnOS ≥ 1.1.3100，x86 平台
- 依赖应用 `python312`（应用中心自动安装）
- 服务端仅使用 Python 标准库，无第三方 pip 依赖

## 构建

本仓库按飞牛官方 Native 应用结构组织（`app/`、`cmd/`、`config/`、`wizard/`、`manifest`、`ICON*.PNG`）。使用 fnpack 打包：

```bash
fnpack build --directory .
```

签名打包需要开发者证书（`fnpack cert import -key developer.key -crt developer.crt` 后执行 `fnpack build`）。

## 许可与反馈

- 许可证：[GPL-3.0](./LICENSE)（GNU General Public License v3.0）
- 问题与建议：欢迎通过 Issues 反馈

更多使用文档与截图会陆续补充。
