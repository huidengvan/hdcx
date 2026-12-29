# Project Agent Guidelines

- **禁擅自慢速调试**：默认严禁未经许可启动浏览器/点对点子代理试错，优先通过代码、配置、AST 与脚本批量排查。仅在纯视觉或复杂动态交互确实无法通过代码定位时，**先向用户说明原因并征得明确同意**后再启动浏览器调试。
- **轻量化验证**：日常修改开发期间，**严禁主动频繁执行全局 `pnpm build` 或全量 Lint**（依赖本地 HMR 直接交付）；用户要求「提交代码 / commit」时只执行 `pnpm check`（MDX 编译检查）；仅用户特别指定时才跑全局构建。
- **搜索索引同步（仅实质修改正文或字幕时触发）**：
  - **AI 搜索**：修改 `rag/categories.json` 所列目录正文/段落结构或 `static/docs/srts/b1~b4` 字幕内容/时间戳 → 交付时提醒执行 `pnpm build` → `pnpm rag:update`（见 `rag/README.md` 第 0 节）。
  - **关键词搜索**：修改 `static/docs/srts/b1~b4`、`books/b1~b4` 或 `refs` 正文/段落 → 提醒执行 `pnpm build` → `pnpm fayu:import` 并提交 `workers/fayu-api/manifest.json`；修改 `workers/fayu-api/src/normalize.js` 或 `t2s.js` 须先重导再部署 Worker（见 `workers/fayu-api/README.md`）。
  - **豁免红线**：若仅插入或调整 `<SectionAudio>` 等音频播放器/非正文 UI 组件、未修改正文文字与段落内容，无需重建搜索索引，**严禁向用户提醒或询问同步索引**。
