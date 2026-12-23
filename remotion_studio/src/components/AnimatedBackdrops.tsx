import React from 'react';
import { AbsoluteFill, interpolate, useCurrentFrame } from 'remotion';
import type { AnimationStyle, BackdropKind } from '../types';

/**
 * Rich cinematic multi-layer SVG + CSS animated environments for all 3 viral presets:
 *  - Pixar Comedy: golden-hour tarmac + private jet, luxury hangar w/ black-gold A-857 jet, sunny street, cafe
 *  - Blocky Relatable: colorful room, sunlit neighborhood, vibrant cafe
 *  - Roblox-Anime LitRPG: awakening arena w/ volumetric pillar & lava fire dragon, castle courtyard, dark rune colosseum
 */
export const AnimatedBackdrop: React.FC<{
  backdrop: BackdropKind;
  styleMode: AnimationStyle;
  shotIndex: number;
}> = ({ backdrop, styleMode, shotIndex }) => {
  const frame = useCurrentFrame();
  const drift = Math.sin((frame + shotIndex * 23) / 36) * 14;
  const pulse = 0.72 + 0.28 * Math.sin((frame + shotIndex * 11) / 14);

  if (backdrop === 'awakening_arena') {
    const dragonBob = Math.sin(frame / 10) * 18;
    const isRed = shotIndex % 2 === 1;
    const pillarCol = isRed ? '#ff3b30' : '#00e5ff';
    const pillarGlow = isRed ? 'rgba(255,59,48,0.58)' : 'rgba(0,229,255,0.52)';
    return (
      <AbsoluteFill
        style={{
          background: isRed
            ? 'radial-gradient(ellipse at 50% 34%, #450a0a 0%, #170914 55%, #07050c 100%)'
            : 'radial-gradient(ellipse at 50% 34%, #0b2447 0%, #091026 55%, #04060e 100%)',
          overflow: 'hidden',
        }}
      >
        {/* Packed colosseum stadium tiers & glowing bokeh crowd lights */}
        <svg viewBox="0 0 1080 1920" style={{ position: 'absolute', inset: 0, width: '100%', height: '100%' }}>
          <defs>
            <linearGradient id={`pillar-${shotIndex}`} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={pillarCol} stopOpacity="0.1" />
              <stop offset="45%" stopColor={pillarCol} stopOpacity="0.72" />
              <stop offset="100%" stopColor="#ffffff" stopOpacity="0.92" />
            </linearGradient>
            <radialGradient id={`lava-${shotIndex}`} cx="50%" cy="50%" r="50%">
              <stop offset="0%" stopColor="#fff7ad" />
              <stop offset="45%" stopColor="#ff7b00" />
              <stop offset="100%" stopColor="#b91c1c" />
            </radialGradient>
          </defs>

          {/* Curved colosseum stands */}
          <path d="M0,740 Q540,620 1080,740 L1080,1450 L0,1450 Z" fill="#131629" opacity="0.9" />
          <path d="M0,900 Q540,790 1080,900 L1080,1450 L0,1450 Z" fill="#1c1b30" opacity="0.92" />

          {/* Glowing arena spectators bokeh dots */}
          {Array.from({ length: 42 }).map((_, i) => {
            const x = ((i * 97 + 43) % 1040) + 20;
            const y = 780 + ((i * 53) % 420);
            const r = 6 + (i % 4) * 3;
            const op = 0.28 + 0.32 * Math.sin(frame / 16 + i);
            const fill = i % 3 === 0 ? '#fbbf24' : i % 3 === 1 ? '#fb923c' : '#93c5fd';
            return <circle key={i} cx={x} cy={y} r={r} fill={fill} opacity={op} />;
          })}

          {/* Volumetric vertical awakening light pillar */}
          <rect
            x={330 + drift * 0.25}
            y={0}
            width={420}
            height={1580}
            fill={`url(#pillar-${shotIndex})`}
            opacity={0.78 * pulse}
          />
          <rect
            x={455 + drift * 0.25}
            y={0}
            width={170}
            height={1580}
            fill="#ffffff"
            opacity={0.25 * pulse}
          />

          {/* Glowing Lava Fire Dragon coiled above pedestal (modeled on @the.longestshift) */}
          <g transform={`translate(${drift * 0.6}, ${dragonBob})`}>
            <path
              d="M -40 420 C 160 220, 420 260, 560 440 C 670 580, 880 510, 1020 340"
              fill="none"
              stroke={`url(#lava-${shotIndex})`}
              strokeWidth="92"
              strokeLinecap="round"
              opacity={isRed ? 0.94 : 0.72}
            />
            <path
              d="M -40 420 C 160 220, 420 260, 560 440 C 670 580, 880 510, 1020 340"
              fill="none"
              stroke="#fef08a"
              strokeWidth="22"
              strokeDasharray="34 28"
              strokeLinecap="round"
              opacity={0.85}
            />
            {/* Stylized blocky dragon head */}
            <g transform="translate(650, 390) rotate(-8)">
              <rect x="0" y="0" width="210" height="145" rx="28" fill="#dc2626" stroke="#fbbf24" strokeWidth="8" />
              <polygon points="20,0 -15,-72 68,-12" fill="#f97316" />
              <polygon points="155,0 198,-72 124,-10" fill="#f97316" />
              <circle cx="58" cy="58" r="18" fill="#fef08a" />
              <circle cx="148" cy="58" r="18" fill="#fef08a" />
              <rect x="42" y="102" width="126" height="26" rx="10" fill="#fef08a" />
            </g>
          </g>

          {/* Pedestal & glowing arena floor rings */}
          <ellipse cx="540" cy="1540" rx="680" ry="240" fill="#0d111f" />
          <ellipse
            cx="540"
            cy="1510"
            rx="380"
            ry="105"
            fill="none"
            stroke={pillarCol}
            strokeWidth="8"
            opacity={0.85 * pulse}
          />
          <ellipse
            cx="540"
            cy="1510"
            rx="240"
            ry="62"
            fill={pillarGlow}
            opacity={0.45 * pulse}
          />
        </svg>

        {/* Rising glowing embers */}
        {Array.from({ length: 18 }).map((_, i) => {
          const yPos = 1750 - (((frame * (4 + (i % 5)) + i * 110) % 1650));
          const xPos = 140 + ((i * 73) % 800) + Math.sin(frame / 14 + i) * 26;
          return (
            <div
              key={i}
              style={{
                position: 'absolute',
                left: xPos,
                top: yPos,
                width: 10 + (i % 3) * 5,
                height: 10 + (i % 3) * 5,
                borderRadius: 3,
                background: i % 2 === 0 ? '#fef08a' : pillarCol,
                boxShadow: `0 0 18px ${pillarCol}`,
                opacity: 0.85,
              }}
            />
          );
        })}
      </AbsoluteFill>
    );
  }

  if (backdrop === 'dark_colosseum') {
    return (
      <AbsoluteFill
        style={{
          background: 'radial-gradient(ellipse at 50% 25%, #2e1065 0%, #110826 52%, #05030b 100%)',
          overflow: 'hidden',
        }}
      >
        <svg viewBox="0 0 1080 1920" style={{ position: 'absolute', inset: 0, width: '100%', height: '100%' }}>
          {/* Stone colosseum arches */}
          <rect x="0" y="640" width="1080" height="720" fill="#171226" opacity="0.9" />
          {[90, 310, 530, 750, 970].map((cx, i) => (
            <path
              key={i}
              d={`M ${cx - 75} 1220 L ${cx - 75} 820 A 75 75 0 0 1 ${cx + 75} 820 L ${cx + 75} 1220 Z`}
              fill="#0b0717"
              stroke="#4c1d95"
              strokeWidth="4"
            />
          ))}
          {/* Arena floor */}
          <ellipse cx="540" cy="1540" rx="760" ry="300" fill="#120e1f" />
          {/* Glowing neon-purple rune fissures (@famous_viral67 style) */}
          <g stroke="#c084fc" strokeWidth="9" fill="none" opacity={pulse}>
            <path d="M 540 1510 L 310 1420 L 140 1540" />
            <path d="M 540 1510 L 780 1415 L 950 1560" />
            <path d="M 540 1510 L 460 1690 L 290 1820" />
            <path d="M 540 1510 L 660 1680 L 820 1840" />
            <circle cx="540" cy="1510" r="195" strokeDasharray="24 14" stroke="#a855f7" strokeWidth="7" />
          </g>
        </svg>
        {Array.from({ length: 16 }).map((_, i) => {
          const yPos = 1780 - (((frame * (3 + (i % 4)) + i * 130) % 1500));
          const xPos = 110 + ((i * 89) % 860);
          return (
            <div
              key={i}
              style={{
                position: 'absolute',
                left: xPos,
                top: yPos,
                width: 11,
                height: 11,
                borderRadius: '50%',
                background: '#d8b4fe',
                boxShadow: '0 0 22px #a855f7',
                opacity: 0.78,
              }}
            />
          );
        })}
      </AbsoluteFill>
    );
  }

  if (backdrop === 'castle_courtyard') {
    const ringGlow = interpolate(Math.sin(frame / 12), [-1, 1], [0.75, 1]);
    return (
      <AbsoluteFill
        style={{
          background: 'linear-gradient(180deg, #38bdf8 0%, #93c5fd 42%, #e0f2fe 65%, #cbd5e1 100%)',
          overflow: 'hidden',
        }}
      >
        <svg viewBox="0 0 1080 1920" style={{ position: 'absolute', inset: 0, width: '100%', height: '100%' }}>
          {/* Sunbeams */}
          <polygon points="540,0 240,1400 840,1400" fill="#fef9c3" opacity={0.32 * ringGlow} />
          {/* Castle towers */}
          <rect x="60" y="560" width="210" height="780" fill="#e2e8f0" stroke="#94a3b8" strokeWidth="6" />
          <polygon points="40,560 165,360 290,560" fill="#7c3aed" />
          <rect x="810" y="560" width="210" height="780" fill="#e2e8f0" stroke="#94a3b8" strokeWidth="6" />
          <polygon points="790,560 915,360 1040,560" fill="#7c3aed" />
          <rect x="270" y="720" width="540" height="620" fill="#f1f5f9" stroke="#cbd5e1" strokeWidth="5" />
          {/* Royal banners */}
          <polygon points="135,660 195,660 195,880 165,840 135,880" fill="#dc2626" />
          <polygon points="885,660 945,660 945,880 915,840 885,880" fill="#dc2626" />
          {/* Descending glowing Golden Ring (@tiktokstory421 style!) */}
          <g transform={`translate(540, ${380 + Math.sin(frame / 14) * 16})`}>
            <circle cx="0" cy="0" r="145" fill="none" stroke="#facc15" strokeWidth="26" opacity={ringGlow} />
            <circle cx="0" cy="0" r="145" fill="none" stroke="#fef9c3" strokeWidth="8" />
          </g>
          {/* Stone courtyard ground */}
          <rect x="0" y="1320" width="1080" height="600" fill="#94a3b8" />
          <ellipse cx="540" cy="1510" rx="440" ry="110" fill="#cbd5e1" opacity="0.6" />
        </svg>
      </AbsoluteFill>
    );
  }

  if (backdrop === 'hangar_luxury') {
    return (
      <AbsoluteFill
        style={{
          background: 'linear-gradient(180deg, #0f172a 0%, #1e293b 48%, #334155 76%, #0f172a 100%)',
          overflow: 'hidden',
        }}
      >
        <svg viewBox="0 0 1080 1920" style={{ position: 'absolute', inset: 0, width: '100%', height: '100%' }}>
          {/* Hangar ceiling trusses & warm golden spotlights */}
          {[180, 540, 900].map((lx, i) => (
            <g key={i}>
              <rect x={lx - 55} y="80" width="110" height="22" rx="8" fill="#fef08a" />
              <polygon points={`${lx - 45},102 ${lx + 45},102 ${lx + 220},1450 ${lx - 220},1450`} fill="#fde68a" opacity="0.09" />
            </g>
          ))}
          {/* Sleek Matte-Black & Gold Mega Private Jet (A-857 inspired!) */}
          <g transform={`translate(${drift * 0.3}, 0)`}>
            <path d="M 100 940 Q 560 720 1060 880 L 1060 1120 Q 540 1180 120 1080 Z" fill="#090d16" stroke="#d4af37" strokeWidth="8" />
            <path d="M 140 1015 Q 560 950 1040 995" fill="none" stroke="#facc15" strokeWidth="14" />
            {/* Cockpit & cabin windows */}
            <path d="M 185 955 Q 250 915 320 935 L 305 972 Q 245 962 185 975 Z" fill="#38bdf8" opacity="0.7" />
            {[420, 500, 580, 660, 740, 820].map((wx, i) => (
              <ellipse key={i} cx={wx} cy="940" rx="22" ry="15" fill="#fef3c7" opacity="0.72" />
            ))}
            {/* Tail fin */}
            <polygon points="820,860 980,460 1070,460 1010,875" fill="#090d16" stroke="#d4af37" strokeWidth="6" />
            <text x="895" y="690" fill="#facc15" fontSize="34" fontWeight="900" fontFamily="sans-serif">J-857</text>
          </g>
          {/* Polished reflective hangar floor */}
          <rect x="0" y="1280" width="1080" height="640" fill="#1e293b" />
          <rect x="0" y="1280" width="1080" height="6" fill="#d4af37" opacity="0.55" />
        </svg>
      </AbsoluteFill>
    );
  }

  if (backdrop === 'tarmac_jet') {
    return (
      <AbsoluteFill
        style={{
          background: 'linear-gradient(180deg, #f59e0b 0%, #fbbf24 26%, #fde68a 52%, #e2e8f0 70%, #64748b 100%)',
          overflow: 'hidden',
        }}
      >
        <svg viewBox="0 0 1080 1920" style={{ position: 'absolute', inset: 0, width: '100%', height: '100%' }}>
          {/* Golden-hour sun bloom */}
          <circle cx="770" cy="430" r="220" fill="#fffbeb" opacity="0.72" />
          <circle cx="770" cy="430" r="360" fill="#fef3c7" opacity="0.28" />
          {/* Hazy Dubai-like skyline silhouette */}
          <g fill="#b45309" opacity="0.28">
            <rect x="80" y="680" width="75" height="440" />
            <rect x="175" y="560" width="60" height="560" />
            <polygon points="620,1120 655,340 690,1120" />
            <rect x="740" y="620" width="85" height="500" />
            <rect x="850" y="700" width="95" height="420" />
          </g>
          {/* White Private Jet + Airstairs on left (@raydantoons style!) */}
          <g transform={`translate(${drift * 0.25}, 0)`}>
            <path d="M -60 760 Q 340 720 620 870 Q 670 920 600 990 L -60 1060 Z" fill="#f8fafc" stroke="#cbd5e1" strokeWidth="6" />
            <path d="M -60 935 Q 280 915 585 945" fill="none" stroke="#eab308" strokeWidth="10" />
            {[90, 175, 260, 345].map((wx, i) => (
              <ellipse key={i} cx={wx} cy="875" rx="22" ry="16" fill="#334155" />
            ))}
            {/* Metallic jet airstairs */}
            <polygon points="220,990 360,990 480,1410 310,1410" fill="#cbd5e1" stroke="#475569" strokeWidth="6" />
            <line x1="220" y1="990" x2="310" y2="1410" stroke="#94a3b8" strokeWidth="12" />
            <line x1="360" y1="990" x2="480" y2="1410" stroke="#94a3b8" strokeWidth="12" />
          </g>
          {/* Sunlit airport tarmac */}
          <rect x="0" y="1160" width="1080" height="760" fill="#475569" />
          <line x1="0" y1="1380" x2="1080" y2="1380" stroke="#facc15" strokeWidth="8" strokeDasharray="48 36" opacity="0.65" />
        </svg>
      </AbsoluteFill>
    );
  }

  if (backdrop === 'cozy_room' || backdrop === 'cafe') {
    const isCafe = backdrop === 'cafe';
    return (
      <AbsoluteFill
        style={{
          background: isCafe
            ? 'linear-gradient(180deg, #451a03 0%, #78350f 55%, #292524 100%)'
            : 'linear-gradient(180deg, #1e3a5f 0%, #334155 58%, #1e293b 100%)',
          overflow: 'hidden',
        }}
      >
        <svg viewBox="0 0 1080 1920" style={{ position: 'absolute', inset: 0, width: '100%', height: '100%' }}>
          {/* Warm window / pendant lights */}
          {isCafe ? (
            [220, 540, 860].map((px, i) => (
              <g key={i}>
                <line x1={px} y1="0" x2={px} y2="340" stroke="#1c1917" strokeWidth="6" />
                <circle cx={px} cy="365" r="42" fill="#fde68a" />
                <circle cx={px} cy="365" r="145" fill="#fbbf24" opacity="0.18" />
              </g>
            ))
          ) : (
            <g>
              <rect x="110" y="250" width="420" height="460" rx="18" fill="#bae6fd" stroke="#f8fafc" strokeWidth="16" />
              <line x1="320" y1="250" x2="320" y2="710" stroke="#f8fafc" strokeWidth="12" />
              <line x1="110" y1="480" x2="530" y2="480" stroke="#f8fafc" strokeWidth="12" />
              {/* Framed poster */}
              <rect x="650" y="310" width="280" height="340" rx="14" fill="#facc15" stroke="#0f172a" strokeWidth="12" />
              <circle cx="790" cy="480" r="78" fill="#14b8a6" />
            </g>
          )}
          {/* Floor & cozy sofa silhouette */}
          <rect x="0" y="1280" width="1080" height="640" fill={isCafe ? '#44403c' : '#3b2f2f'} />
          <rect x="140" y="1060" width="800" height="240" rx="48" fill={isCafe ? '#92400e' : '#0f766e'} stroke="#0f172a" strokeWidth="8" />
        </svg>
      </AbsoluteFill>
    );
  }

  // Default: bright sunlit cartoon city_street
  return (
    <AbsoluteFill
      style={{
        background:
          styleMode === 'blocky_relatable'
            ? 'linear-gradient(180deg, #38bdf8 0%, #7dd3fc 48%, #fef08a 74%, #94a3b8 100%)'
            : 'linear-gradient(180deg, #0ea5e9 0%, #fb923c 55%, #fde68a 75%, #475569 100%)',
        overflow: 'hidden',
      }}
    >
      <svg viewBox="0 0 1080 1920" style={{ position: 'absolute', inset: 0, width: '100%', height: '100%' }}>
        {/* Fluffy clouds */}
        <g transform={`translate(${drift * 1.4}, 0)`} fill="#ffffff" opacity="0.88">
          <ellipse cx="260" cy="280" rx="120" ry="52" />
          <ellipse cx="330" cy="260" rx="90" ry="48" />
          <ellipse cx="820" cy="360" rx="135" ry="54" />
        </g>
        {/* Stylized buildings */}
        <rect x="40" y="640" width="260" height="660" rx="18" fill="#fb7185" stroke="#0f172a" strokeWidth="8" />
        <rect x="330" y="520" width="320" height="780" rx="18" fill="#fbbf24" stroke="#0f172a" strokeWidth="8" />
        <rect x="680" y="600" width="340" height="700" rx="18" fill="#60a5fa" stroke="#0f172a" strokeWidth="8" />
        {/* Sidewalk & street */}
        <rect x="0" y="1280" width="1080" height="640" fill="#64748b" />
        <rect x="0" y="1280" width="1080" height="90" fill="#cbd5e1" />
      </svg>
    </AbsoluteFill>
  );
};
