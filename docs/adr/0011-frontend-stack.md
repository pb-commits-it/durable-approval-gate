# D11 · Frontend: TypeScript, Preact and Vite, one scene model drawn twice

Status: accepted with the project architecture (G-ARCH). A change to this decision needs the project owner's approval.

## Decision

The console is TypeScript and Preact, built with Vite into a static bundle. One isometric scene model is drawn twice: first as a static SVG engraving (the first paint and the reduced-motion view), then upgraded to raw WebGL2 with hatching shaders on first interaction or when the page is idle. Under reduced motion no WebGL context is created. Fonts are OFL faces, self-hosted and subset. Node is a build tool only, never a runtime daemon.

Rejected: three.js. The scene needs only isometric line and hatch rendering, which a small custom renderer covers in a fraction of the bundle.
