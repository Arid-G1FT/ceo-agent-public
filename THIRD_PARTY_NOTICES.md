# Third-party dependencies and attribution

The project's original source is offered under MIT. This does not relicense separately copyrighted code, dependency packages, models or runtime tools. Third-party packages are resolved through the pinned/locked manifests, Python requirements and Docker image declarations; they retain their own license and notice terms. They are not bundled as dependency binaries in this source tree.

Referenced integrations include OpenAI Codex, DeepSeek, DSH, Kimi, DeerFlow, Railway, Tailscale, React, FastAPI, Pydantic, the Model Context Protocol SDK, PostgreSQL, and Phoenix. These names identify interoperability targets, not project ownership or sponsorship. Model weights, externally built images and provider services are not redistributed here. Consult their upstream terms before downloading or deploying them. The public source contains an original schematic SVG in place of the historical private garage image.

## Retained upstream notice

The DeerFlow checkpoint-schema reference is derived from the upstream version ec3f3d4d22cf87b39ef180c7b2ab782359bca0d4. Its [pinned upstream LICENSE](https://github.com/bytedance/deer-flow/blob/ec3f3d4d22cf87b39ef180c7b2ab782359bca0d4/LICENSE) is MIT, with ByteDance and DeerFlow Authors copyright notices. The notice is retained in [licenses/deer-flow-MIT.txt](licenses/deer-flow-MIT.txt); the upstream backend.tar and container images are not bundled.

The tactical display is adapted from [Cyber Daddy agent-display v2.0.0](https://github.com/cyberdaddyleo/agent-display/tree/89362ddbfb89da8d7d0c4f536d42607ce75fc899) under MIT, Copyright (c) 2026 cyberdaddy. Its original license is retained in [apps/web/src/display/LICENSE.upstream](apps/web/src/display/LICENSE.upstream) and in the distributed HTML and JavaScript. Only this MIT-licensed upstream version is incorporated; no later noncommercial release is bundled.
