import { useEffect, useMemo, useRef, type ReactNode } from "react";
import { Icon } from "./kit";

// Standalone downloads include their own page title, source scope and the associated answer paragraph.
// Render the authorized Plotly fragment in an opaque frame. Keep the original download and copy paths intact.
function preview(html: string, scope?: string) {
  const doc = new DOMParser().parseFromString(html, "text/html");
  const plot = doc.querySelector<HTMLElement>(".plotly-graph-div");
  const height = plot?.style.height;
  const caption = [...doc.querySelectorAll("body > p:not([data-answer-explanation])")]
    .map(node => node.textContent?.trim()).filter(text => text && text !== scope?.trim()).join(" · ");
  // The chart page names the palette it was drawn with. Series it coloured explicitly (one colour per method or
  // curve family) are mapped onto the same positions of the current theme's chart palette.
  const light = doc.querySelector("meta[name='kratos-chart-palette']")?.getAttribute("content")?.split(",") ?? [];
  const bridge = `<script>
    addEventListener("message", event => {
      if (event.source !== parent || event.data?.type !== "plot-theme") return;
      const { font, size, color, grid, paper, palette, timeSeries } = event.data;
      const plot = document.querySelector(".plotly-graph-div");
      if (!plot?.layout) return;
      const axis = { automargin: true, gridcolor: grid, linecolor: grid, color: color };
      const changes = {
        "title.text": "", height: innerHeight, "margin.t": 20, paper_bgcolor: paper, plot_bgcolor: paper, colorway: palette,
        "font.family": font, "font.size": size, "font.color": color
      };
      for (const key of Object.keys(plot.layout).filter(name => /^[xy]axis[0-9]*$/.test(name))) {
        for (const [name, value] of Object.entries(axis)) changes[key + "." + name] = value;
      }
      // Backtest traces can precede the history. Plotly otherwise puts the first
      // dates it encounters at the left, even when the history starts earlier.
      const x = plot.layout.xaxis;
      if (timeSeries && x?.type === "category" && !x.categoryorder && !x.categoryarray &&
          plot.data.every(trace => Array.isArray(trace.x) && trace.x.every(label =>
            typeof label === "string" && /^[0-9]{4}-[0-9]{2}-[0-9]{2}(T[0-9]{2}:[0-9]{2}:[0-9]{2})?$/.test(label)))) {
        changes["xaxis.categoryorder"] = "category ascending";
      }
      Plotly.relayout(plot, changes);
      const light = ${JSON.stringify(light)};
      plot.data.forEach((trace, index) => {
        const patch = {};
        for (const path of ["line.color", "marker.color", "error_y.color"]) {
          const value = path.split(".").reduce((node, key) => node?.[key], trace);
          const tone = typeof value === "string" ? light.findIndex(hex => value.toLowerCase() === hex) : -1;
          if (tone >= 0) patch[path] = palette[tone];
        }
        if (Object.keys(patch).length) Plotly.restyle(plot, patch, [index]);
      });
    });
  </script>`;
  return {
    height: height?.endsWith("px") ? parseFloat(height) : 420,
    src: `<!doctype html><meta charset="utf-8"><style>html,body{margin:0;height:100%}</style>${plot?.parentElement?.innerHTML ?? ""}${bridge}`,
    caption,
  };
}

export function ChartPreview({ html, title, actions, scope, method }: {
  html: string; title: string; actions?: ReactNode; scope?: string; method?: string;
}) {
  const frame = useRef<HTMLIFrameElement>(null);
  const plot = useMemo(() => html ? preview(html, scope) : undefined, [html, scope]);
  function syncTheme() {
    const node = frame.current;
    if (!node) return;
    const style = getComputedStyle(node);
    node.contentWindow?.postMessage({ type: "plot-theme", timeSeries: method?.startsWith("time."),
      font: style.fontFamily, size: parseFloat(style.fontSize),
      paper: style.backgroundColor, color: style.getPropertyValue("--text-2").trim(),
      palette: [1, 2, 3, 4, 5, 6].map(n => style.getPropertyValue("--chart-" + n).trim()),
      grid: style.getPropertyValue("--border").trim() }, "*");
  }
  useEffect(() => {
    const observer = new MutationObserver(syncTheme);
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => observer.disconnect();
  }, []);
  return <>
    {plot && <iframe title={title} className="sz-plot" sandbox="allow-scripts" srcDoc={plot.src}
      height={plot.height} ref={frame} onLoad={syncTheme} />}
    {(actions || plot?.caption) && <div className="sk-chart__foot">
      {plot?.caption && <><Icon name="info" className="ic-13" /><span>{plot.caption}</span></>}
      <span className="sk-spacer" />{actions}
    </div>}
  </>;
}
