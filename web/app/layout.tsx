import type { ReactNode } from "react";
import "../../docs/design/prototypes/v0.3-web-v2/assets/tokens.css";
import "../../docs/design/prototypes/v0.3-web-v2/assets/components.css";
import "katex/dist/katex.min.css";
import "./workspace.css";

export const metadata = { title: "StartZero" };

export default function Layout({ children }: { children: ReactNode }) {
  return (
    <html lang="zh-CN" data-palette="b" data-theme="light" suppressHydrationWarning>
      <body>{children}</body>
    </html>
  );
}
