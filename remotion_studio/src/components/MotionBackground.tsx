import React from 'react';
import { AbsoluteFill, interpolate, useCurrentFrame, useVideoConfig } from 'remotion';

const THEME_PALETTES: Record<
  string,
  { bg1: string; bg2: string; orb1: string; orb2: string; accent: string }
> = {
  cyber: {
    bg1: '#050816',
    bg2: '#0b1228',
    orb1: 'rgba(56, 189, 248, 0.28)',
    orb2: 'rgba(129, 140, 248, 0.24)',
    accent: '#38bdf8',
  },
  obsidian: {
    bg1: '#06070a',
    bg2: '#111827',
    orb1: 'rgba(251, 191, 36, 0.22)',
    orb2: 'rgba(56, 189, 248, 0.20)',
    accent: '#fbbf24',
  },
  emerald: {
    bg1: '#03120e',
    bg2: '#071f1a',
    orb1: 'rgba(52, 211, 153, 0.28)',
    orb2: 'rgba(56, 189, 248, 0.20)',
    accent: '#34d399',
  },
  sunset: {
    bg1: '#140714',
    bg2: '#220b1f',
    orb1: 'rgba(251, 113, 133, 0.28)',
    orb2: 'rgba(251, 191, 36, 0.22)',
    accent: '#fb7185',
  },
};

export const MotionBackground: React.FC<{
  theme?: string;
  accentColor?: string;
  channelTag?: string;
}> = ({ theme = 'cyber', accentColor, channelTag = 'J.A.R.V.I.S' }) => {
  const frame = useCurrentFrame();
  const { durationInFrames } = useVideoConfig();
  const pal = THEME_PALETTES[theme] || THEME_PALETTES.cyber;
  const accent = accentColor || pal.accent;

  const progressPct = Math.min(100, Math.max(0, (frame / Math.max(1, durationInFrames - 1)) * 100));
  const orb1X = interpolate(Math.sin(frame / 45), [-1, 1], [-80, 120]);
  const orb1Y = interpolate(Math.cos(frame / 55), [-1, 1], [-60, 110]);
  const orb2X = interpolate(Math.cos(frame / 50), [-1, 1], [620, 820]);
  const orb2Y = interpolate(Math.sin(frame / 40), [-1, 1], [1180, 1460]);
  const gridShift = (frame * 0.45) % 48;

  return (
    <AbsoluteFill
      style={{
        background: `radial-gradient(circle at 50% 24%, ${pal.bg2} 0%, ${pal.bg1} 75%)`,
        overflow: 'hidden',
        fontFamily:
          '-apple-system, BlinkMacSystemFont, "SF Pro Display", "Helvetica Neue", Inter, sans-serif',
      }}
    >
      {/* Animated subtle architectural grid */}
      <div
        style={{
          position: 'absolute',
          inset: -60,
          backgroundImage: `linear-gradient(rgba(148,163,184,0.065) 1px, transparent 1px), linear-gradient(90deg, rgba(148,163,184,0.065) 1px, transparent 1px)`,
          backgroundSize: '48px 48px',
          transform: `translateY(${gridShift}px)`,
        }}
      />

      {/* Ambient drifting glow orbs */}
      <div
        style={{
          position: 'absolute',
          left: orb1X,
          top: orb1Y,
          width: 680,
          height: 680,
          borderRadius: '50%',
          background: `radial-gradient(circle, ${pal.orb1} 0%, transparent 68%)`,
          filter: 'blur(24px)',
        }}
      />
      <div
        style={{
          position: 'absolute',
          left: orb2X,
          top: orb2Y,
          width: 640,
          height: 640,
          borderRadius: '50%',
          background: `radial-gradient(circle, ${pal.orb2} 0%, transparent 68%)`,
          filter: 'blur(28px)',
        }}
      />

      {/* Top retention progress bar */}
      <div
        style={{
          position: 'absolute',
          top: 0,
          left: 0,
          right: 0,
          height: 8,
          background: 'rgba(148, 163, 184, 0.14)',
        }}
      >
        <div
          style={{
            height: '100%',
            width: `${progressPct}%`,
            background: `linear-gradient(90deg, ${accent}, #ffffff)`,
            boxShadow: `0 0 18px ${accent}`,
          }}
        />
      </div>

      {/* Subtle top-left brand pill */}
      <div
        style={{
          position: 'absolute',
          top: 64,
          left: 60,
          display: 'flex',
          alignItems: 'center',
          gap: 12,
          padding: '10px 22px',
          borderRadius: 999,
          background: 'rgba(15, 23, 42, 0.62)',
          border: `1px solid ${accent}55`,
          color: '#e2e8f0',
          fontSize: 22,
          fontWeight: 700,
          letterSpacing: '0.12em',
          textTransform: 'uppercase',
        }}
      >
        <span
          style={{
            width: 12,
            height: 12,
            borderRadius: '50%',
            background: accent,
            boxShadow: `0 0 14px ${accent}`,
          }}
        />
        <span>{channelTag}</span>
      </div>
    </AbsoluteFill>
  );
};
