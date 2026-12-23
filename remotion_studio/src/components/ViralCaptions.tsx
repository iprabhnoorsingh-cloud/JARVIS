import React, { useMemo } from 'react';
import { interpolate, spring, useCurrentFrame, useVideoConfig } from 'remotion';
import type { AnimationStyle, RpgStatPopup, WordTiming } from '../types';

interface CaptionChunk {
  words: WordTiming[];
  startSec: number;
  endSec: number;
}

/**
 * Authentic Instagram/Shorts viral captions modeled directly on @raydantoons, @thehussworld,
 * @tiktokstory421, @famous_viral67, and @the.longestshift:
 *  - ZERO dark pill boxes or UI clutter
 *  - Bold heavy rounded typography with thick crisp black outline + drop shadow
 *  - Dynamic semantic color-coding (yellow hooks, crimson threats, fiery orange powers, cyan RPG skills)
 */
export const ViralCaptions: React.FC<{
  words: WordTiming[];
  styleMode: AnimationStyle;
}> = ({ words, styleMode }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const nowSec = frame / fps;

  const chunks = useMemo<CaptionChunk[]>(() => {
    if (!words || words.length === 0) return [];
    const maxWords = styleMode === 'roblox_litrpg' ? 2 : styleMode === 'blocky_relatable' ? 3 : 4;
    const maxChars = styleMode === 'roblox_litrpg' ? 14 : styleMode === 'blocky_relatable' ? 20 : 24;
    const out: CaptionChunk[] = [];
    let cur: WordTiming[] = [];
    let chars = 0;

    for (const w of words) {
      const speakerChanged = cur.length > 0 && w.speaker && cur[cur.length - 1].speaker && w.speaker !== cur[cur.length - 1].speaker;
      const gap = cur.length > 0 ? w.startSec - cur[cur.length - 1].endSec : 0;
      const endsSentence = cur.length > 0 && /[.!?]$/.test(cur[cur.length - 1].text);
      if (
        cur.length >= maxWords ||
        chars + w.text.length > maxChars ||
        speakerChanged ||
        gap > 0.35 ||
        endsSentence
      ) {
        if (cur.length > 0) {
          out.push({
            words: cur,
            startSec: cur[0].startSec,
            endSec: cur[cur.length - 1].endSec + 0.1,
          });
        }
        cur = [w];
        chars = w.text.length;
      } else {
        cur.push(w);
        chars += w.text.length + 1;
      }
    }
    if (cur.length > 0) {
      out.push({
        words: cur,
        startSec: cur[0].startSec,
        endSec: cur[cur.length - 1].endSec + 0.22,
      });
    }
    return out;
  }, [words, styleMode]);

  const active = chunks.find((c) => nowSec >= c.startSec - 0.04 && nowSec <= c.endSec);
  if (!active) return null;

  const startFrame = Math.floor(active.startSec * fps);
  const pop = spring({
    frame: Math.max(0, frame - startFrame),
    fps,
    config: { damping: 12, stiffness: 260, mass: 0.65 },
  });

  const isUpper = styleMode === 'blocky_relatable' || styleMode === 'roblox_litrpg';
  const fontSize = styleMode === 'roblox_litrpg' ? 92 : styleMode === 'blocky_relatable' ? 76 : 68;
  const strokeWidth = styleMode === 'roblox_litrpg' ? 14 : 11;

  return (
    <div
      style={{
        position: 'absolute',
        left: 44,
        right: 44,
        bottom: styleMode === 'roblox_litrpg' ? 340 : 285,
        display: 'flex',
        justifyContent: 'center',
        pointerEvents: 'none',
        zIndex: 40,
      }}
    >
      <div
        style={{
          display: 'inline-flex',
          flexWrap: 'wrap',
          justifyContent: 'center',
          alignItems: 'center',
          gap: styleMode === 'roblox_litrpg' ? '12px 34px' : '10px 26px',
          maxWidth: 960,
          transform: `scale(${0.86 + pop * 0.14})`,
        }}
      >
        {active.words.map((w, idx) => {
          const isSpeaking = nowSec >= w.startSec - 0.03 && nowSec <= w.endSec + 0.07;
          const color =
            w.color ||
            (styleMode === 'blocky_relatable' && isSpeaking ? '#FFD60A' : '#FFFFFF');
          const txt = isUpper ? w.text.toUpperCase() : w.text;

          return (
            <span
              key={`${w.startSec}-${idx}`}
              style={{
                fontFamily:
                  '"Arial Rounded MT Bold", "SF Pro Rounded", "Helvetica Neue", Arial, sans-serif',
                fontSize,
                fontWeight: 900,
                lineHeight: 1.08,
                letterSpacing: styleMode === 'roblox_litrpg' ? '0.02em' : '-0.01em',
                color,
                WebkitTextStroke: `${strokeWidth}px #000000`,
                paintOrder: 'stroke fill',
                textShadow: isSpeaking
                  ? `0 8px 0 #000000, 0 14px 28px rgba(0,0,0,0.9), 0 0 24px ${color}66`
                  : '0 8px 0 #000000, 0 12px 24px rgba(0,0,0,0.85)',
                transform: isSpeaking ? 'scale(1.08) translateY(-4px)' : 'scale(1)',
                display: 'inline-block',
              }}
            >
              {txt}
            </span>
          );
        })}
      </div>
    </div>
  );
};

/**
 * Solo-Leveling / @tiktokstory421 style glowing RPG Stat Notification Window (`STRENGTH x10`, `XP GAIN x50`).
 */
export const RpgStatHud: React.FC<{
  stat?: RpgStatPopup;
  durationInFrames: number;
}> = ({ stat, durationInFrames }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  if (!stat || !stat.label) return null;

  const accent = stat.color || '#22c55e';
  const pop = spring({ frame, fps, config: { damping: 12, stiffness: 220 } });
  const fadeOut = interpolate(
    frame,
    [Math.max(0, durationInFrames - 8), durationInFrames],
    [1, 0],
    { extrapolateLeft: 'clamp', extrapolateRight: 'clamp' }
  );

  return (
    <div
      style={{
        position: 'absolute',
        top: 235,
        left: 0,
        right: 0,
        display: 'flex',
        justifyContent: 'center',
        pointerEvents: 'none',
        zIndex: 35,
        opacity: Math.min(pop, fadeOut),
        transform: `translateY(${(1 - pop) * -45}px) scale(${0.84 + pop * 0.16})`,
      }}
    >
      <div
        style={{
          minWidth: 520,
          padding: '22px 44px',
          borderRadius: 18,
          background: 'rgba(6, 12, 24, 0.86)',
          border: `4px solid ${accent}`,
          boxShadow: `0 0 38px ${accent}99, inset 0 0 24px ${accent}33`,
          textAlign: 'center',
        }}
      >
        <div
          style={{
            fontSize: 22,
            fontWeight: 900,
            letterSpacing: '0.24em',
            color: accent,
            marginBottom: 8,
            textTransform: 'uppercase',
          }}
        >
          [ SYSTEM NOTIFICATION ]
        </div>
        <div
          style={{
            fontSize: 44,
            fontWeight: 900,
            letterSpacing: '0.06em',
            color: '#ffffff',
            textShadow: `0 0 18px ${accent}`,
          }}
        >
          {stat.label}
        </div>
        <div
          style={{
            fontSize: 72,
            fontWeight: 900,
            color: accent,
            lineHeight: 1.05,
            marginTop: 4,
            textShadow: `0 0 30px ${accent}`,
          }}
        >
          {stat.value}
        </div>
      </div>
    </div>
  );
};
