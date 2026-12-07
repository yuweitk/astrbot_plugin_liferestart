# 人生重开模拟器插件

适用于 AstrBot 的人生重开模拟器插件。发 `/重开` 就能随机生成一段全新人生。

---

## 功能特点

- 随机生成人生属性（颜值、智力、体质、家境）
- 随机天赋与人生事件
- 生成图片展示完整人生轨迹
- 支持群聊开关控制

---

## 安装

在 AstrBot 管理面板打开「插件 → 安装插件 → 从链接安装」，粘贴仓库地址。也可以下载 ZIP 从文件安装。

```text
https://github.com/yuweitk/astrbot_plugin_liferestart
```

---

## 使用方法

### 基础指令

| 指令 | 说明 |
| --- | --- |
| `/人生重来` | 选择「随缘一程」或「亲自落笔」 |
| `/重开` | 同 `/人生重来` |
| `/重开帮助` | 显示帮助信息 |
| `/人生重开开` | 启用插件 |
| `/人生重开关` | 禁用插件 |

### 游戏说明

进入后会先选择模式：

- **随缘一程**：保留原随机模式，直接随机天赋/属性并生成完整人生长图
- **亲自落笔**：10 选 3 天赋 → 分配 20 点属性 → 逐年走完一生 → 查看统计/成就/再次重开

互动模式使用 Markdown 卡片和内联按钮；原随机长图模式没有删除。

---

## 数据文件

插件的人生物语全部来自本地 JSON，不联网、不调用 AI：

| 文件 | 内容 |
| --- | --- |
| `data/age.json` | 各年龄段的属性成长与事件池（约 1.9MB） |
| `data/events.json` | 人生事件库 |
| `data/talents.json` | 天赋库 |
| `data/achievement.json` | 成就定义 |

---

## 注意事项

- 本插件依赖图片渲染（t2i）来展示人生结果，若图片无法生成请检查 AstrBot 的 t2i 服务配置。
- 数据全部本地化，抽人生不消耗 AI 额度。

---

## 致谢

- 原项目：[lifeRestart](https://github.com/VickScarlet/lifeRestart)
- 原 Bot 适配：[DaiShengSheng](https://github.com/DaiShengSheng/lifeRestart_bot)

---

### 只测试过 QQofficial 平台，其他平台可能会有错误。本插件采用 AI 编写，如有 bug，本人计算机小白，一概不知。

### 以下是我写的其它插件

### https://github.com/yuweitk/astrbot_plugin_64gua

### https://github.com/yuweitk/astrbot_plugin_zhuge

### https://github.com/yuweitk/astrbot_plugin_zhanxing

### https://github.com/yuweitk/astrbot_plugin_runes

### https://github.com/yuweitk/astrbot_plugin_sensoji
