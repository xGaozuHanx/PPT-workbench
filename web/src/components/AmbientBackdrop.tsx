import { memo, useEffect, useRef, useState } from "react";
import type { ThemePreference } from "../hooks/useTheme";

interface Props {
  theme: ThemePreference;
  fxEnabled: boolean;
}

interface Star3D {
  x: number;
  y: number;
  z: number;
  size: number;
  colorIdx: number;
}

const TARGET_FPS = 30;
const FRAME_INTERVAL_MS = 1000 / TARGET_FPS;

function createHorizonGlowSprite(colors: [string, string, string]): HTMLCanvasElement {
  const off = document.createElement("canvas");
  off.width = 160;
  off.height = 64;
  const octx = off.getContext("2d");
  if (!octx) return off;

  // Horizontal color ribbon
  const hGrad = octx.createLinearGradient(0, 0, off.width, 0);
  hGrad.addColorStop(0, colors[0]);
  hGrad.addColorStop(0.5, colors[1]);
  hGrad.addColorStop(1, colors[2]);
  octx.fillStyle = hGrad;
  octx.fillRect(0, 0, off.width, off.height);

  // Soft vertical alpha feathering via destination-in mask (zero runtime Gaussian blur cost)
  octx.globalCompositeOperation = "destination-in";
  const vMask = octx.createLinearGradient(0, 0, 0, off.height);
  vMask.addColorStop(0, "rgba(0,0,0,0)");
  vMask.addColorStop(0.28, "rgba(0,0,0,0.65)");
  vMask.addColorStop(0.5, "rgba(0,0,0,1)");
  vMask.addColorStop(0.72, "rgba(0,0,0,0.65)");
  vMask.addColorStop(1, "rgba(0,0,0,0)");
  octx.fillStyle = vMask;
  octx.fillRect(0, 0, off.width, off.height);
  octx.globalCompositeOperation = "source-over";
  return off;
}

/**
 * Interactive 3D perspective horizon grid + depth-projected parallax starfield canvas.
 * Optimized for low GPU overhead: pre-baked offscreen horizon glow (no per-frame ctx.filter blur),
 * DPR capped at 1.5, throttled to 30fps, honors prefers-reduced-motion, pauses on hidden tab,
 * and memoized to avoid re-renders on SSE updates.
 */
export const AmbientBackdrop = memo(function AmbientBackdrop({ theme, fxEnabled }: Props) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [reducedMotion, setReducedMotion] = useState<boolean>(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return false;
    return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  });

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    const onChange = () => setReducedMotion(mq.matches);
    onChange();
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, []);

  useEffect(() => {
    if (!fxEnabled) return;
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    let width = window.innerWidth;
    let height = window.innerHeight;
    let dpr = Math.min(window.devicePixelRatio || 1, 1.5);

    const resize = () => {
      width = window.innerWidth;
      height = window.innerHeight;
      dpr = Math.min(window.devicePixelRatio || 1, 1.5);
      canvas.width = Math.floor(width * dpr);
      canvas.height = Math.floor(height * dpr);
      canvas.style.width = `${width}px`;
      canvas.style.height = `${height}px`;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };
    resize();

    const palettes: Record<
      ThemePreference,
      {
        stars: string[];
        gridH: string;
        gridV: string;
        horizonGlow: [string, string, string];
      }
    > = {
      light: {
        stars: ["#6366f1", "#06b6d4", "#ec4899", "#8b5cf6", "#10b981"],
        gridH: "rgba(99, 102, 241, 0.2)",
        gridV: "rgba(14, 165, 233, 0.18)",
        horizonGlow: ["rgba(99,102,241,0.2)", "rgba(6,182,212,0.18)", "rgba(236,72,153,0.14)"],
      },
      dark: {
        stars: ["#818cf8", "#38bdf8", "#34d399", "#c084fc"],
        gridH: "rgba(99, 102, 241, 0.2)",
        gridV: "rgba(56, 189, 248, 0.16)",
        horizonGlow: ["rgba(99,102,241,0.22)", "rgba(56,189,248,0.16)", "rgba(16,185,129,0.12)"],
      },
      cyber: {
        stars: ["#22d3ee", "#c084fc", "#f472b6", "#38bdf8", "#a855f7"],
        gridH: "rgba(192, 132, 252, 0.3)",
        gridV: "rgba(34, 211, 238, 0.26)",
        horizonGlow: ["rgba(168,85,247,0.3)", "rgba(34,211,238,0.24)", "rgba(244,114,182,0.18)"],
      },
    };
    const pal = palettes[theme];
    const glowSprite = createHorizonGlowSprite(pal.horizonGlow);

    const starCount = 64;
    const maxDepth = 1000;
    const stars: Star3D[] = Array.from({ length: starCount }, (_, i) => ({
      x: (Math.random() - 0.5) * 1800,
      y: (Math.random() - 0.5) * 1100,
      z: Math.random() * maxDepth + 40,
      size: 1.2 + Math.random() * 2.1,
      colorIdx: i % pal.stars.length,
    }));

    const mouse = { tx: 0, ty: 0, x: 0, y: 0 };
    const onMouseMove = (e: MouseEvent) => {
      mouse.tx = (e.clientX / Math.max(1, width) - 0.5) * 2;
      mouse.ty = (e.clientY / Math.max(1, height) - 0.5) * 2;
    };
    window.addEventListener("resize", resize);
    if (!reducedMotion) {
      window.addEventListener("mousemove", onMouseMove, { passive: true });
    }

    let rafId = 0;
    let hidden = document.hidden;
    let zScroll = 0;
    let lastRenderTime = 0;

    const renderFrame = (dtScale: number) => {
      if (!reducedMotion) {
        mouse.x += (mouse.tx - mouse.x) * Math.min(1, 0.05 * dtScale);
        mouse.y += (mouse.ty - mouse.y) * Math.min(1, 0.05 * dtScale);
        zScroll = (zScroll + 0.55 * dtScale) % 100;
      }

      ctx.clearRect(0, 0, width, height);

      const cx = width * 0.52 + mouse.x * 46;
      const horizonY = height * 0.42 + mouse.y * 28;

      // 1. Pre-baked soft horizon atmospheric ribbon (zero ctx.filter Gaussian blur per frame)
      ctx.drawImage(glowSprite, 0, horizonY - 125, width, 250);

      // 2. 3D Perspective Floor Grid receding to vanishing point (cx, horizonY)
      const floorTop = horizonY + 12;
      const floorH = Math.max(120, height - floorTop + 40);
      const numRows = 12;
      ctx.strokeStyle = pal.gridH;
      for (let i = 0; i < numRows; i++) {
        const rawT = ((i * (100 / numRows) + zScroll) % 100) / 100;
        const t = rawT * rawT;
        const y = floorTop + t * floorH;
        const alpha = Math.min(1, t * 1.45) * (theme === "light" ? 0.85 : 0.9);
        ctx.beginPath();
        ctx.globalAlpha = alpha;
        ctx.lineWidth = 0.75 + t * 0.8;
        ctx.moveTo(0, y);
        ctx.lineTo(width, y);
        ctx.stroke();
      }

      // Single shared vertical gradient across all column lines
      const colGrad = ctx.createLinearGradient(0, floorTop, 0, height);
      colGrad.addColorStop(0, "transparent");
      colGrad.addColorStop(0.28, pal.gridV);
      colGrad.addColorStop(1, pal.gridH);
      ctx.strokeStyle = colGrad;
      ctx.globalAlpha = 0.85;
      ctx.lineWidth = 0.9;

      const numCols = 18;
      const spreadBottom = width * 2.2;
      ctx.beginPath();
      for (let i = -numCols / 2; i <= numCols / 2; i++) {
        const ratio = i / (numCols / 2);
        const topX = cx + ratio * width * 0.14;
        const botX = cx + ratio * spreadBottom * 0.55;
        ctx.moveTo(topX, floorTop);
        ctx.lineTo(botX, height + 20);
      }
      ctx.stroke();
      ctx.globalAlpha = 1;

      // 3. 3D Depth-Projected Flying Nebula Particles with Bokeh Halo
      const fov = 420;
      for (let i = 0; i < stars.length; i++) {
        const s = stars[i];
        if (!reducedMotion) {
          s.z -= 1.05 * dtScale;
          if (s.z <= 24) {
            s.x = (Math.random() - 0.5) * 1800;
            s.y = (Math.random() - 0.5) * 1100;
            s.z = maxDepth;
          }
        }
        const scale = fov / s.z;
        const sx = cx + (s.x - mouse.x * 160) * scale;
        const sy = horizonY + (s.y - mouse.y * 110) * scale;
        if (sx < -30 || sx > width + 30 || sy < -30 || sy > height + 30) continue;

        const depthRatio = 1 - s.z / maxDepth;
        const r = Math.max(0.8, s.size * scale * 0.95);
        const color = pal.stars[s.colorIdx];
        const alpha = Math.min(0.95, depthRatio * 1.15);

        if (r > 1.6) {
          ctx.beginPath();
          ctx.fillStyle = color;
          ctx.globalAlpha = alpha * (theme === "light" ? 0.22 : 0.28);
          ctx.arc(sx, sy, r * 3.1, 0, Math.PI * 2);
          ctx.fill();
        }
        ctx.beginPath();
        ctx.fillStyle = color;
        ctx.globalAlpha = alpha;
        ctx.arc(sx, sy, r, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.globalAlpha = 1;
    };

    if (reducedMotion) {
      // Draw a single static frame with zero rAF loop
      renderFrame(0);
      const onResizeStatic = () => {
        resize();
        renderFrame(0);
      };
      window.removeEventListener("resize", resize);
      window.addEventListener("resize", onResizeStatic);
      return () => {
        window.removeEventListener("resize", onResizeStatic);
      };
    }

    const draw = (now: number) => {
      rafId = 0;
      if (hidden) return;
      if (lastRenderTime && now - lastRenderTime < FRAME_INTERVAL_MS) {
        rafId = window.requestAnimationFrame(draw);
        return;
      }
      const elapsed = lastRenderTime ? Math.min(100, now - lastRenderTime) : 33.3;
      lastRenderTime = now;
      // Scale movement relative to original 60fps step (16.67ms)
      renderFrame(elapsed / 16.67);
      rafId = window.requestAnimationFrame(draw);
    };

    const onVisibility = () => {
      hidden = document.hidden;
      if (hidden) {
        if (rafId) {
          window.cancelAnimationFrame(rafId);
          rafId = 0;
        }
        lastRenderTime = 0;
      } else if (!rafId) {
        lastRenderTime = 0;
        rafId = window.requestAnimationFrame(draw);
      }
    };
    document.addEventListener("visibilitychange", onVisibility);

    if (!hidden) {
      rafId = window.requestAnimationFrame(draw);
    }

    return () => {
      if (rafId) window.cancelAnimationFrame(rafId);
      window.removeEventListener("resize", resize);
      window.removeEventListener("mousemove", onMouseMove);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [theme, fxEnabled, reducedMotion]);

  return (
    <div className="pointer-events-none fixed inset-0 z-0 overflow-hidden" aria-hidden="true">
      {fxEnabled && (
        <>
          {!reducedMotion && (
            <>
              <div className="aurora-orb aurora-orb-1" />
              <div className="aurora-orb aurora-orb-2" />
              <div className="aurora-orb aurora-orb-3" />
            </>
          )}
          <canvas ref={canvasRef} className="absolute inset-0 h-full w-full" />
        </>
      )}
      <div className="top-laser-beam" />
    </div>
  );
});
