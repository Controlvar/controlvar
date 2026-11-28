import Head from "next/head";
import { PanelApp, PANEL_HEADING } from "@/visual-editor/PanelApp";

/**
 * The visual editor's panel (#1545), exported as `visual-editor/panel.html`
 * and served by `location = /visual-editor/panel` in frontend/nginx.conf
 * with headers of its own. `_app.tsx` renders it with no provider and no
 * shell (src/utils/routes.ts, `isolated`).
 */
export default function VisualEditorPanelPage() {
  return (
    <>
      <Head>
        <meta name="viewport" content="width=device-width, initial-scale=1" />
        <title>{PANEL_HEADING}</title>
      </Head>
      <PanelApp />
    </>
  );
}
