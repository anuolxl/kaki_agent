# Kaki 布偶猫图标

![Kaki 布偶猫](../src/kaki/ui/icon.png)

当前图标采用用户提供的 `kaki_6.jpeg`：蓝眼睛布偶猫趴在米色窗框上，青色背景与底部 “Kaki” 字样共同构成完整图案。保留原图的完整构图、不透明米色底和配色。应用内其他控件与状态颜色沿用现有设计。

## 唯一源图与派生文件

- 图标源文件：`src/kaki/resources/kaki-ragdoll.png`，2048×2048 RGBA，由用户JPEG转为PNG；RGB像素与读取并校正EXIF方向后的原图逐像素一致。
- 界面资源：`src/kaki/ui/icon.png`，256×256 RGBA，由源图使用Pillow LANCZOS等比缩小。
- 安装产物：`Kaki.app/Contents/Resources/Kaki.icns`，安装器由同一源图生成macOS多尺寸图标；另复制源图为 `Kaki.png`。
- Dock、Finder、侧栏、欢迎页、assistant头像及favicon使用同一图案。源图带不透明背景，资源不要求包含透明像素。
- 用户JPEG的SHA256：`f1381aa9756fd132dc944b822edc0d0867c35b9ab62ec86a98e0369933f13233`。上述PNG源文件已纳入仓库，不依赖Downloads目录即可重新安装。

## 更新与重新安装

```bash
uv run python scripts/install_macos_app.py
open "$HOME/Applications/Kaki.app"
```

安装器从`uv tool dir --bin`定位已安装的kaki-app解释器，不受`uv run`的开发venv PATH影响；其它环境可显式指定`--executable`。启动器signature包含图标源文件字节，换图后会自动重建匹配的bundle；图标替换不要求修改Agent版本号。旧的自有Kaki.app保存在KAKI_HOME/backups。任务空闲时重启App，使Cocoa运行时图标和网页资源重新加载；不通过清空会话数据或重启系统Dock刷新图标。
