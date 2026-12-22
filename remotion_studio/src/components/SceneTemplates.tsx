import React from 'react';
import { AbsoluteFill, interpolate, spring, useCurrentFrame, useVideoConfig } from 'remotion';
import type { ReelScene } from '../types';

const SceneShell: React.FC<{
  children: React.ReactNode;
  durationInFrames: number;
}> = ({ children, durationInFrames }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  const enter = spring({ frame, fps, config: { damping: 16, stiffness: 160 } });
  const exit = interpolate(
    frame,
    [Math.max(0, durationInFrames - 8), durationInFrames],
    [1, 0],
    { extrapolateLeft: 'clamp', extrapolateRight: 'clamp' }
  );

  return (
    <AbsoluteFill
      style={{
        padding: '175px 68px 430px 68px',
        display: 'flex',
        flexDirection: 'column',
        justifyContent: 'center',
        alignItems: 'center',
        opacity: Math.min(enter, exit),
        transform: `translateY(${(1 - enter) * 44}px) scale(${0.96 + enter * 0.04})`,
      }}
    >
      {children}
    </AbsoluteFill>
  );
};

const BadgePill: React.FC<{ text?: string; accent: string }> = ({ text, accent }) => {
  if (!text) return null;
  return (
    <div
      style={{
        padding: '10px 26px',
        borderRadius: 999,
        background: `${accent}24`,
        border: `2px solid ${accent}88`,
        color: accent,
        fontSize: 24,
        fontWeight: 800,
        letterSpacing: '0.1em',
        textTransform: 'uppercase',
        marginBottom: 28,
      }}
    >
      {text}
    </div>
  );
};

export const SceneRenderer: React.FC<{
  scene: ReelScene;
  accent: string;
  durationInFrames: number;
}> = ({ scene, accent, durationInFrames }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  if (scene.kind === 'hook') {
    const lineW = interpolate(frame, [4, 24], [0, 340], { extrapolateRight: 'clamp' });
    return (
      <SceneShell durationInFrames={durationInFrames}>
        <BadgePill text={scene.badge || 'STOP SCROLLING'} accent={accent} />
        <div
          style={{
            fontSize: 84,
            fontWeight: 900,
            lineHeight: 1.06,
            textAlign: 'center',
            letterSpacing: '-0.03em',
            color: '#ffffff',
            textShadow: '0 10px 40px rgba(0,0,0,0.55)',
          }}
        >
          {scene.headline}
        </div>
        <div
          style={{
            height: 8,
            width: lineW,
            borderRadius: 999,
            background: `linear-gradient(90deg, transparent, ${accent}, transparent)`,
            marginTop: 34,
            marginBottom: 30,
          }}
        />
        {scene.subtext ? (
          <div
            style={{
              fontSize: 36,
              fontWeight: 500,
              lineHeight: 1.35,
              textAlign: 'center',
              color: '#cbd5e1',
              maxWidth: 860,
            }}
          >
            {scene.subtext}
          </div>
        ) : null}
      </SceneShell>
    );
  }

  if (scene.kind === 'stat') {
    const target = Number(scene.statValue ?? 100);
    const countProgress = spring({ frame, fps, config: { damping: 22, stiffness: 80 } });
    const displayNum = Number.isInteger(target)
      ? Math.round(target * countProgress).toLocaleString()
      : (target * countProgress).toFixed(1);
    const barPct = interpolate(countProgress, [0, 1], [6, 94]);

    return (
      <SceneShell durationInFrames={durationInFrames}>
        <BadgePill text={scene.badge || 'KEY METRIC'} accent={accent} />
        <div
          style={{
            width: '100%',
            padding: '54px 44px',
            borderRadius: 38,
            background: 'rgba(15, 23, 42, 0.72)',
            border: `2px solid ${accent}55`,
            boxShadow: `0 24px 70px rgba(0,0,0,0.55), 0 0 60px ${accent}1f`,
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
          }}
        >
          <div
            style={{
              fontSize: 148,
              fontWeight: 900,
              lineHeight: 1,
              letterSpacing: '-0.04em',
              color: accent,
              textShadow: `0 0 42px ${accent}66`,
            }}
          >
            {scene.statPrefix || ''}
            {displayNum}
            {scene.statSuffix || ''}
          </div>
          <div
            style={{
              fontSize: 38,
              fontWeight: 700,
              color: '#f8fafc',
              marginTop: 22,
              textAlign: 'center',
            }}
          >
            {scene.statLabel || scene.headline}
          </div>
          <div
            style={{
              width: '100%',
              height: 18,
              borderRadius: 999,
              background: 'rgba(148,163,184,0.18)',
              marginTop: 34,
              overflow: 'hidden',
            }}
          >
            <div
              style={{
                height: '100%',
                width: `${barPct}%`,
                borderRadius: 999,
                background: `linear-gradient(90deg, ${accent}, #ffffff)`,
              }}
            />
          </div>
          {scene.subtext ? (
            <div style={{ fontSize: 30, color: '#94a3b8', marginTop: 26, textAlign: 'center' }}>
              {scene.subtext}
            </div>
          ) : null}
        </div>
      </SceneShell>
    );
  }

  if (scene.kind === 'code') {
    const lines = scene.codeLines && scene.codeLines.length > 0 ? scene.codeLines : [scene.headline];
    const totalChars = lines.join('\n').length;
    const revealed = Math.floor(
      interpolate(frame, [6, Math.max(24, durationInFrames - 18)], [0, totalChars], {
        extrapolateLeft: 'clamp',
        extrapolateRight: 'clamp',
      })
    );
    let remaining = revealed;
    const shownLines = lines.map((ln) => {
      if (remaining <= 0) return '';
      const take = ln.slice(0, remaining);
      remaining -= ln.length + 1;
      return take;
    });

    return (
      <SceneShell durationInFrames={durationInFrames}>
        <BadgePill text={scene.badge || '100% CODE · $0 TOKENS'} accent={accent} />
        <div
          style={{
            fontSize: 54,
            fontWeight: 800,
            color: '#ffffff',
            textAlign: 'center',
            marginBottom: 32,
            lineHeight: 1.15,
          }}
        >
          {scene.headline}
        </div>
        <div
          style={{
            width: '100%',
            borderRadius: 28,
            background: '#0a0f1d',
            border: `2px solid ${accent}44`,
            boxShadow: '0 26px 70px rgba(0,0,0,0.65)',
            overflow: 'hidden',
          }}
        >
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: 12,
              padding: '18px 24px',
              background: 'rgba(30, 41, 59, 0.72)',
              borderBottom: '1px solid rgba(148,163,184,0.16)',
            }}
          >
            <span style={{ width: 16, height: 16, borderRadius: '50%', background: '#fb7185' }} />
            <span style={{ width: 16, height: 16, borderRadius: '50%', background: '#fbbf24' }} />
            <span style={{ width: 16, height: 16, borderRadius: '50%', background: '#34d399' }} />
            <span
              style={{
                marginLeft: 14,
                fontSize: 22,
                fontFamily: 'Menlo, Monaco, monospace',
                color: '#94a3b8',
              }}
            >
              {scene.codeTitle || 'JarvisReel.tsx'}
            </span>
          </div>
          <div
            style={{
              padding: '30px 28px',
              fontFamily: 'Menlo, Monaco, "SF Mono", monospace',
              fontSize: 28,
              lineHeight: 1.62,
              color: '#e2e8f0',
              whiteSpace: 'pre-wrap',
            }}
          >
            {shownLines.map((txt, idx) => (
              <div key={idx} style={{ display: 'flex', gap: 18 }}>
                <span style={{ color: '#475569', userSelect: 'none', minWidth: 28 }}>{idx + 1}</span>
                <span style={{ color: txt.trim().startsWith('//') ? '#64748b' : idx === 0 ? accent : '#e2e8f0' }}>
                  {txt}
                </span>
              </div>
            ))}
          </div>
        </div>
      </SceneShell>
    );
  }

  if (scene.kind === 'compare') {
    const leftItems = scene.leftItems || ['Slow manual editing', 'Paid video credits'];
    const rightItems = scene.rightItems || ['100% React + Remotion', '$0 video tokens forever'];
    return (
      <SceneShell durationInFrames={durationInFrames}>
        <BadgePill text={scene.badge || 'THE DIFFERENCE'} accent={accent} />
        <div
          style={{
            fontSize: 56,
            fontWeight: 800,
            color: '#ffffff',
            textAlign: 'center',
            marginBottom: 34,
          }}
        >
          {scene.headline}
        </div>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 26, width: '100%' }}>
          <div
            style={{
              padding: '30px 32px',
              borderRadius: 28,
              background: 'rgba(127, 29, 29, 0.28)',
              border: '2px solid rgba(248, 113, 113, 0.45)',
            }}
          >
            <div style={{ fontSize: 26, fontWeight: 800, color: '#fca5a5', letterSpacing: '0.08em', marginBottom: 14 }}>
              ✕ {scene.leftLabel || 'OLD WAY'}
            </div>
            {leftItems.map((it, i) => (
              <div key={i} style={{ fontSize: 34, color: '#e2e8f0', marginTop: 8 }}>
                • {it}
              </div>
            ))}
          </div>
          <div
            style={{
              padding: '34px 32px',
              borderRadius: 28,
              background: 'rgba(6, 78, 59, 0.34)',
              border: `2px solid ${accent}`,
              boxShadow: `0 0 42px ${accent}2e`,
            }}
          >
            <div style={{ fontSize: 26, fontWeight: 800, color: accent, letterSpacing: '0.08em', marginBottom: 14 }}>
              ✓ {scene.rightLabel || 'CODE-FIRST WAY'}
            </div>
            {rightItems.map((it, i) => (
              <div key={i} style={{ fontSize: 36, fontWeight: 700, color: '#ffffff', marginTop: 8 }}>
                • {it}
              </div>
            ))}
          </div>
        </div>
      </SceneShell>
    );
  }

  if (scene.kind === 'steps') {
    const bullets = scene.bullets && scene.bullets.length > 0 ? scene.bullets : [scene.headline];
    return (
      <SceneShell durationInFrames={durationInFrames}>
        <BadgePill text={scene.badge || 'PLAYBOOK'} accent={accent} />
        <div
          style={{
            fontSize: 56,
            fontWeight: 900,
            color: '#ffffff',
            textAlign: 'center',
            marginBottom: 34,
            lineHeight: 1.15,
          }}
        >
          {scene.headline}
        </div>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 22, width: '100%' }}>
          {bullets.slice(0, 4).map((b, i) => {
            const sp = spring({ frame: Math.max(0, frame - i * 8), fps, config: { damping: 16, stiffness: 170 } });
            return (
              <div
                key={i}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 24,
                  padding: '26px 30px',
                  borderRadius: 26,
                  background: 'rgba(15, 23, 42, 0.78)',
                  border: `2px solid ${accent}44`,
                  opacity: sp,
                  transform: `translateX(${(1 - sp) * 50}px)`,
                }}
              >
                <div
                  style={{
                    minWidth: 58,
                    height: 58,
                    borderRadius: 18,
                    background: accent,
                    color: '#050816',
                    fontSize: 32,
                    fontWeight: 900,
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                  }}
                >
                  {i + 1}
                </div>
                <div style={{ fontSize: 34, fontWeight: 700, color: '#f8fafc', lineHeight: 1.25 }}>{b}</div>
              </div>
            );
          })}
        </div>
      </SceneShell>
    );
  }

  // 'cta' closing scene
  const pulse = 1 + Math.sin(frame / 8) * 0.03;
  return (
    <SceneShell durationInFrames={durationInFrames}>
      <BadgePill text={scene.badge || 'BUILT WITH CODE'} accent={accent} />
      <div
        style={{
          fontSize: 72,
          fontWeight: 900,
          lineHeight: 1.08,
          textAlign: 'center',
          color: '#ffffff',
          marginBottom: 36,
        }}
      >
        {scene.headline}
      </div>
      <div
        style={{
          padding: '24px 48px',
          borderRadius: 999,
          background: accent,
          color: '#050816',
          fontSize: 36,
          fontWeight: 900,
          boxShadow: `0 0 46px ${accent}88`,
          transform: `scale(${pulse})`,
        }}
      >
        {scene.subtext || 'Save & Follow for More'}
      </div>
    </SceneShell>
  );
};
