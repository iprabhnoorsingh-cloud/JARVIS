import React, { useMemo } from 'react';
import { spring, useCurrentFrame, useVideoConfig } from 'remotion';
import type { WordTiming } from '../types';

interface WordChunk {
  words: WordTiming[];
  startSec: number;
  endSec: number;
}

/**
 * Viral word-by-word kinetic subtitles synchronized to exact Neural TTS timestamps.
 * Positioned in the vertical safe zone above YouTube Shorts / IG Reels overlays.
 */
export const KineticCaptions: React.FC<{
  words: WordTiming[];
  accentColor?: string;
}> = ({ words, accentColor = '#38bdf8' }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const nowSec = frame / fps;

  const chunks = useMemo<WordChunk[]>(() => {
    if (!words || words.length === 0) return [];
    const out: WordChunk[] = [];
    let cur: WordTiming[] = [];
    let charCount = 0;
    for (const w of words) {
      const pauseGap = cur.length > 0 ? w.startSec - cur[cur.length - 1].endSec : 0;
      if (cur.length >= 4 || charCount + w.text.length > 22 || pauseGap > 0.45) {
        if (cur.length > 0) {
          out.push({
            words: cur,
            startSec: cur[0].startSec,
            endSec: cur[cur.length - 1].endSec + 0.12,
          });
        }
        cur = [w];
        charCount = w.text.length;
      } else {
        cur.push(w);
        charCount += w.text.length + 1;
      }
    }
    if (cur.length > 0) {
      out.push({
        words: cur,
        startSec: cur[0].startSec,
        endSec: cur[cur.length - 1].endSec + 0.25,
      });
    }
    return out;
  }, [words]);

  const activeChunk = chunks.find((c) => nowSec >= c.startSec - 0.05 && nowSec <= c.endSec);
  if (!activeChunk) return null;

  const chunkStartFrame = Math.floor(activeChunk.startSec * fps);
  const pop = spring({
    frame: Math.max(0, frame - chunkStartFrame),
    fps,
    config: { damping: 14, stiffness: 220, mass: 0.7 },
  });

  return (
    <div
      style={{
        position: 'absolute',
        left: 54,
        right: 54,
        bottom: 230,
        display: 'flex',
        justifyContent: 'center',
        pointerEvents: 'none',
      }}
    >
      <div
        style={{
          display: 'inline-flex',
          flexWrap: 'wrap',
          justifyContent: 'center',
          gap: '10px 14px',
          padding: '20px 30px',
          borderRadius: 28,
          background: 'rgba(5, 9, 20, 0.82)',
          border: `2px solid ${accentColor}55`,
          boxShadow: '0 20px 50px rgba(0,0,0,0.6)',
          transform: `scale(${0.92 + pop * 0.08})`,
        }}
      >
        {activeChunk.words.map((w, idx) => {
          const isSpeaking = nowSec >= w.startSec - 0.03 && nowSec <= w.endSec + 0.08;
          return (
            <span
              key={`${w.startSec}-${idx}`}
              style={{
                fontSize: 52,
                fontWeight: 900,
                lineHeight: 1.15,
                letterSpacing: '-0.02em',
                color: isSpeaking ? accentColor : '#f8fafc',
                textShadow: isSpeaking
                  ? `0 0 26px ${accentColor}aa, 0 4px 12px rgba(0,0,0,0.9)`
                  : '0 4px 12px rgba(0,0,0,0.85)',
                transform: isSpeaking ? 'scale(1.08) translateY(-3px)' : 'scale(1)',
                display: 'inline-block',
              }}
            >
              {w.text}
            </span>
          );
        })}
      </div>
    </div>
  );
};
