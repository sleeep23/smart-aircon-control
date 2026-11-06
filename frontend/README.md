# Louver operations dashboard

React + TypeScript + Vite, with [shadcn/ui](https://ui.shadcn.com/) New York / Radix components and Lucide icons. UI source lives here; the Python server serves the built output in `../src/aircon_control/web/`.

```bash
npm ci
npm run build
```

Use Node.js 22. The Pi needs only the Python package and its existing camera environment. Build and commit the static output together with source changes. See [live console](../docs/live-console.md) for runtime behavior and the distinction between draft, camera-computed, requested, dispatched and estimated angles.

`src/components/ui/` contains components installed from the official shadcn registry. Local adaptations include a Korean dialog close label, a named slider thumb, and color-only tab transitions. The dashboard retains Radix keyboard navigation and focus management. No remote fonts, scripts or CDN runtime are required.

The backend state/transport read models are tested by `tests/test_dashboard.py` and `tests/test_web_http.py`. Browser verification covers explicit mode changes, view-only tabs, draft/apply separation, lease retention across tabs, auto-mode locking, nested raw details, long log scrolling, disconnection, camera errors and laptop/mobile layouts.
