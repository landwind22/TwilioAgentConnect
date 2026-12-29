import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import tokens from "../tokens.json";

const GLOBALS_PATH = path.resolve(__dirname, "../../app/globals.css");
const globalsCss = fs.readFileSync(GLOBALS_PATH, "utf8");

function luminance(hex: string): number {
  const clean = hex.replace("#", "");
  const [r, g, b] = [0, 2, 4].map((offset) => {
    const channel = parseInt(clean.slice(offset, offset + 2), 16) / 255;
    return channel <= 0.03928 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrastRatio(fg: string, bg: string): number {
  const l1 = luminance(fg);
  const l2 = luminance(bg);
  return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
}

interface ColorValue {
  colorSpace: string;
  components: number[];
  alpha?: number;
  hex: string;
}

const primitiveColors = tokens.primitive.color as unknown as Record<string, { $value: ColorValue }>;
const primitiveRadii = tokens.primitive.radius as unknown as Record<
  string,
  { $value: { value: number; unit: string } }
>;

function resolveColor(ref: string): string {
  const name = /^\{primitive\.color\.([^}]+)\}$/.exec(ref)?.[1] ?? "";
  const entry = primitiveColors[name];
  if (!entry) throw new Error(`Unresolved token reference: ${ref}`);
  return entry.$value.hex;
}

function toHex(value: string): string {
  return value.startsWith("#") ? value : resolveColor(value);
}

function oklchCss({ components: [l, c, h] }: ColorValue): string {
  return `oklch(${l.toFixed(4)} ${c.toFixed(4)} ${h.toFixed(2)})`;
}

function radiusCss(name: string): string {
  const { value, unit } = primitiveRadii[name].$value;
  return `${value}${unit}`;
}

function toCssValue(value: string | ColorValue): string {
  if (typeof value !== "string") {
    const match = Object.entries(primitiveColors).find(
      ([name, entry]) => !name.startsWith("$") && oklchCss(entry.$value) === oklchCss(value),
    );
    if (!match || match[1].$value.hex !== value.hex || value.alpha === undefined) {
      throw new Error(`Translucent colour matches no primitive: ${value.hex}`);
    }
    return `color-mix(in srgb, var(--p-${match[0]}) ${Math.round(value.alpha * 100)}%, transparent)`;
  }
  const [, group, name] = /^\{(primitive\.color|primitive\.radius|semantic\.light)\.([^}]+)\}$/.exec(value) ?? [];
  if (group === "primitive.color" && name in primitiveColors) return `var(--p-${name})`;
  if (group === "primitive.radius" && name in primitiveRadii) return radiusCss(name);
  if (group === "semantic.light" && name in tokens.semantic.light) return `var(--${name})`;
  throw new Error(`Unresolved token reference: ${value}`);
}

describe("Aegis Voice 3-layer DTCG design system", () => {
  it("mirrors all primitive, semantic, and component token values in globals.css", () => {
    for (const [name, entry] of Object.entries(tokens.primitive.color)) {
      if (name.startsWith("$")) continue;
      const { $value } = entry as { $value: ColorValue };
      expect($value.colorSpace).toBe("oklch");
      expect(globalsCss).toContain(`--p-${name}: ${$value.hex};`);
      expect(globalsCss).toContain(`--p-${name}: ${oklchCss($value)};`);
    }
    for (const name of Object.keys(tokens.primitive.radius)) {
      if (name.startsWith("$")) continue;
      expect(globalsCss).toContain(`--ops-radius-${name}: ${radiusCss(name)};`);
    }
    for (const group of [
      tokens.semantic.light,
      tokens.semantic.dark,
      tokens.semantic.highContrast.light,
      tokens.semantic.highContrast.dark,
      tokens.component,
    ]) {
      for (const [name, entry] of Object.entries(group)) {
        if (name.startsWith("$")) continue;
        const cssVal = toCssValue((entry as { $value: string | ColorValue }).$value);
        expect(globalsCss, `--${name}`).toContain(`--${name}: ${cssVal};`);
      }
    }
  });

  it("contains zero raw hex literals outside the :root primitive declarations", () => {
    const afterPrimitivesStart = globalsCss.indexOf("--font-public-sans:");
    expect(afterPrimitivesStart).toBeGreaterThan(0);
    const nonPrimitiveCss = globalsCss.slice(afterPrimitivesStart);
    expect(nonPrimitiveCss).not.toMatch(/#[0-9a-fA-F]{3,8}\b/);
  });

  it("includes required 2026 standards hooks, badge variants, and alert classes", () => {
    expect(globalsCss).toContain("@supports (color: oklch(");
    expect(globalsCss).toContain("@media (prefers-contrast: more)");
    expect(globalsCss).toContain("@media (forced-colors: active)");
    expect(globalsCss).toContain("@media (prefers-reduced-motion: reduce)");
    expect(globalsCss).toContain("@media print");
    expect(globalsCss).toContain("scrollbar-gutter: stable;");
    const utilitiesIdx = globalsCss.indexOf("@layer utilities {");
    expect(utilitiesIdx).toBeGreaterThan(0);
    const utilitiesBlock = globalsCss.slice(utilitiesIdx);
    expect(utilitiesBlock).toContain("@media (pointer: coarse)");
    expect(utilitiesBlock).toContain("@media (prefers-reduced-motion: reduce)");
    expect(utilitiesBlock).toContain("@media (forced-colors: active)");
    const printBlock = globalsCss.slice(globalsCss.indexOf("@media print {"));
    for (const resetVar of ["--accent-tint", "--ok-tint", "--warn-tint", "--danger-tint"]) {
      expect(printBlock).toContain(`${resetVar}:`);
    }
    expect(printBlock).toContain('[class*="max-h-"]');
    for (const [variant, cssVar] of [
      ["neutral", "--text-secondary"],
      ["accent", "--accent-text"],
      ["ok", "--ok"],
      ["warn", "--warn"],
      ["danger", "--danger"],
    ]) {
      expect(globalsCss).toMatch(
        new RegExp(`\\.ops-badge-${variant}\\s*\\{[^}]*color:\\s*var\\(${cssVar}\\)`, "s"),
      );
    }
    for (const variant of ["accent", "warn", "danger"]) {
      expect(globalsCss).toContain(`.ops-alert-${variant}`);
    }
  });

  it("passes WCAG 2.2 AA (>=4.5:1) for light and dark text tokens including active states", () => {
    const l = tokens.semantic.light;
    const d = tokens.semantic.dark;
    const white = tokens.primitive.color["slate-0"].$value.hex;
    const pairs: Array<[string, string, string]> = [
      ["light primary/surface", l["text-primary"].$value, l["bg-surface"].$value],
      ["light secondary/surface", l["text-secondary"].$value, l["bg-surface"].$value],
      ["light muted/rail", l["text-muted"].$value, l["bg-rail"].$value],
      ["light accent-text/tint", l["accent-text"].$value, l["accent-tint"].$value],
      ["light white/accent", white, l.accent.$value],
      ["light ok/tint", l.ok.$value, l["ok-tint"].$value],
      ["light ok/bg-active", l.ok.$value, l["bg-active"].$value],
      ["light warn/tint", l.warn.$value, l["warn-tint"].$value],
      ["light danger/tint", l.danger.$value, l["danger-tint"].$value],
      ["light danger-active", l["danger-active-text"].$value, l["danger-active-bg"].$value],
      ["dark primary/surface", d["text-primary"].$value, d["bg-surface"].$value],
      ["dark secondary/surface", d["text-secondary"].$value, d["bg-surface"].$value],
      ["dark muted/rail", d["text-muted"].$value, d["bg-rail"].$value],
      ["dark accent-text/tint", d["accent-text"].$value, d["accent-tint"].$value],
      ["dark white/accent", white, d.accent.$value],
      ["dark white/accent-hover", white, d["accent-hover"].$value],
      ["dark ok/tint", d.ok.$value, d["ok-tint"].$value],
      ["dark warn/tint", d.warn.$value, d["warn-tint"].$value],
      ["dark danger/tint", d.danger.$value, d["danger-tint"].$value],
      ["dark danger-active", d["danger-active-text"].$value, d["danger-active-bg"].$value],
    ];
    for (const [label, fg, bg] of pairs) {
      expect(contrastRatio(toHex(fg), toHex(bg)), label).toBeGreaterThanOrEqual(4.5);
    }
  });

  it("passes WCAG 2.2 SC 1.4.11 (>=3.0:1) for interactive control boundaries", () => {
    const l = tokens.semantic.light;
    const d = tokens.semantic.dark;
    const pairs: Array<[string, string, string]> = [
      ["light border-control/surface", l["border-control"].$value, l["bg-surface"].$value],
      ["light border-control/canvas", l["border-control"].$value, l["bg-canvas"].$value],
      ["light border-control/rail", l["border-control"].$value, l["bg-rail"].$value],
      ["light border-strong/surface", l["border-strong"].$value, l["bg-surface"].$value],
      ["light danger-border-control/surface", l["danger-border-control"].$value, l["bg-surface"].$value],
      ["light warn-border-control/surface", l["warn-border-control"].$value, l["bg-surface"].$value],
      ["light accent-border-control/tint", l["accent-border-control"].$value, l["accent-tint"].$value],
      ["dark border-control/surface", d["border-control"].$value, d["bg-surface"].$value],
      ["dark border-control/canvas", d["border-control"].$value, d["bg-canvas"].$value],
      ["dark border-control/rail", d["border-control"].$value, d["bg-rail"].$value],
      ["dark border-strong/surface", d["border-strong"].$value, d["bg-surface"].$value],
      ["dark danger-border-control/surface", d["danger-border-control"].$value, d["bg-surface"].$value],
      ["dark warn-border-control/surface", d["warn-border-control"].$value, d["bg-surface"].$value],
      ["dark accent-border-control/tint", d["accent-border-control"].$value, d["accent-tint"].$value],
    ];
    for (const [label, fg, bg] of pairs) {
      expect(contrastRatio(toHex(fg), toHex(bg)), label).toBeGreaterThanOrEqual(3.0);
    }
  });

  it.each(["light", "dark"] as const)(
    "keeps high-contrast %s text at 7:1 on every neutral background, hovered and pressed included",
    (theme) => {
      const palette = { ...tokens.semantic[theme], ...tokens.semantic.highContrast[theme] };
      const textTokens = ["text-primary", "text-secondary", "text-muted", "ok", "warn", "danger"] as const;
      const backgrounds = ["bg-surface", "bg-canvas", "bg-rail", "bg-hover", "bg-active"] as const;
      for (const text of textTokens) {
        for (const background of backgrounds) {
          expect(
            contrastRatio(toHex(palette[text].$value), toHex(palette[background].$value)),
            `${text} on ${background}`,
          ).toBeGreaterThanOrEqual(7.0);
        }
      }
    },
  );

  it("passes WCAG 2.2 AAA (>=7.0:1) in prefers-contrast: more for both themes", () => {
    const l = tokens.semantic.light;
    const lh = tokens.semantic.highContrast.light;
    const d = tokens.semantic.dark;
    const dh = tokens.semantic.highContrast.dark;
    const white = tokens.primitive.color["slate-0"].$value.hex;
    const pairs: Array<[string, string, string]> = [
      ["light HC secondary/surface", lh["text-secondary"].$value, l["bg-surface"].$value],
      ["light HC muted/rail", lh["text-muted"].$value, l["bg-rail"].$value],
      ["light HC white/accent", white, lh.accent.$value],
      ["light HC white/accent-hover", white, lh["accent-hover"].$value],
      ["light HC accent/tint", lh["accent-text"].$value, l["accent-tint"].$value],
      ["light HC ok/tint", lh.ok.$value, l["ok-tint"].$value],
      ["light HC warn/tint", lh.warn.$value, l["warn-tint"].$value],
      ["light HC danger/tint", lh.danger.$value, l["danger-tint"].$value],
      ["light HC danger-active", l["danger-active-text"].$value, lh["danger-active-bg"].$value],
      ["dark HC secondary/surface", dh["text-secondary"].$value, d["bg-surface"].$value],
      ["dark HC muted/hover", dh["text-muted"].$value, d["bg-hover"].$value],
      ["dark HC white/accent", white, dh.accent.$value],
      ["dark HC white/accent-hover", white, dh["accent-hover"].$value],
      ["dark HC accent/tint", dh["accent-text"].$value, d["accent-tint"].$value],
      ["dark HC ok/tint", dh.ok.$value, d["ok-tint"].$value],
      ["dark HC warn/tint", dh.warn.$value, d["warn-tint"].$value],
      ["dark HC danger/tint", dh.danger.$value, d["danger-tint"].$value],
      ["dark HC danger-active", d["danger-active-text"].$value, d["danger-active-bg"].$value],
    ];
    for (const [label, fg, bg] of pairs) {
      expect(contrastRatio(toHex(fg), toHex(bg)), label).toBeGreaterThanOrEqual(7.0);
    }
  });
});
