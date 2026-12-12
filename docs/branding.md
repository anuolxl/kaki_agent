# Kaki 布偶猫图标

![Kaki 布偶猫](../src/kaki/ui/icon.png)

采用正面布偶猫头像：黑褐耳尖和面罩、灰色过渡、暖白鼻梁和脸颊。透明轮廓避免把白底或棋盘格带入 Dock，外圈留白保护耳尖。App 界面继续使用白灰底、褐色细节，运行、完成和失败的语义色保留。

## 唯一源图与派生文件

- 原始设计：`src/kaki/resources/kaki-ragdoll.png`，1254×1254 RGBA，保留生成结果。
- 界面资源：`src/kaki/ui/icon.png`，256×256 RGBA，Pillow LANCZOS 等比缩小。
- 安装产物：`Kaki.app/Contents/Resources/Kaki.icns`，由同一源图转换，含 macOS 多尺寸；另复制源图为 `Kaki.png`。
- 侧栏、欢迎页、assistant 头像、favicon 和 Dock/Finder 使用同一形象。旧 `icon.svg` 已移除。

设计由内置 imagegen 生成（透明背景模式）；没有借用其他产品图标。只对生成结果做尺寸和容器转换，没有另绘一套 Dock 图标。重新生成时先检查 16、32、256px 及 Dock 的可读性，再统一替换源图和网页派生文件，并递增版本使本机启动器缓存失效。

## 最终生成提示词

```text
Use case: logo-brand. Create ONE finished app-icon mascot asset for Kaki, a local coding assistant. A front-facing fluffy ragdoll cat head and a small soft chest ruff, centered and nearly symmetric, filling the square with a clean recognizable silhouette and all ear tips visible. Distinct ragdoll face: warm ivory-white inverted-V blaze, white muzzle and fluffy white cheeks, deep seal-brown and near-black ears and eye mask, slate gray shadows and gentle taupe/milk-chocolate transitions. Palette dominated strictly by black, white, gray and warm brown; eyes luminous smoky gray with tiny ivory highlights, no saturated blue or orange. Expression calm, clever, welcoming, mouth closed with a tiny dark nose. Premium softly sculpted illustration with restrained plush-fur texture, simplified bold masses and crisp clean edges, designed to remain readable as a 16px favicon and macOS Dock icon. Face large, not a full-body kitten. Generous 7 percent transparent safety padding around the silhouette. Transparent background with real alpha; no colored square, no ground shadow, no checkerboard, no text, no letter K, no badges, no props, no watermark. 1024 by 1024 square composition.
```
