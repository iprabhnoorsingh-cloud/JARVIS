import React from 'react';
import { spring, useCurrentFrame, useVideoConfig } from 'remotion';
import type { CastMember, CharacterEmotion } from '../types';

/**
 * Expressive animated 3D-shaded stylized character puppet supporting all 3 viral styles:
 *  - `pixar`: smooth gradient Pixar proportions, expressive eyebrows, blinking glossy eyes, accessories
 *  - `blocky`: glossy LEGO/Roblox rounded-square toy head, spiky block hair, 2D comic sweat/rage overlays
 *  - `roblox_anime`: blocky torso + huge glowing anime eyes + spiky anime hair + aura ring & sparks
 *
 * Driven by real 30fps PCM audio-amplitude lip-sync (`mouthLevel` 0.0 -> 1.0)!
 */
export const CharacterPuppet: React.FC<{
  member: CastMember;
  emotion: CharacterEmotion;
  isSpeaking: boolean;
  mouthLevel: number;
  facing?: 'left' | 'right' | 'front';
  scale?: number;
}> = ({ member, emotion, isSpeaking, mouthLevel, facing = 'front', scale = 1 }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const av = member.avatar || {};
  const renderType = av.renderType || 'pixar';
  const skin = av.skin || '#e2ab84';
  const hairColor = av.hairColor || '#1f1a18';
  const shirtColor = av.shirtColor || '#1e293b';
  const accentColor = av.accentColor || '#facc15';
  const auraColor = av.auraColor || '#00f0ff';
  const accessories = av.accessories || [];

  // Spring entry + natural breathing + speech-driven head/body bounce
  const enter = spring({ frame, fps, config: { damping: 14, stiffness: 180 } });
  const breath = Math.sin(frame / 18) * 5;
  const talkBounce = isSpeaking ? -mouthLevel * 18 : 0;
  const headTilt = isSpeaking
    ? Math.sin(frame / 5) * (2.5 + mouthLevel * 4.5)
    : Math.sin(frame / 26) * 1.4;
  const shockedShake = emotion === 'shocked' || emotion === 'angry' ? Math.sin(frame * 1.9) * 4 : 0;

  // Natural automatic eye blink every ~95 frames
  const blinkPhase = (frame + (member.id.charCodeAt(0) || 0) * 17) % 96;
  const isBlinking = blinkPhase >= 92 && emotion !== 'shocked';

  const flipX = facing === 'left' ? -1 : 1;
  const isBlocky = renderType === 'blocky' || renderType === 'roblox_anime';
  const isAnime = renderType === 'roblox_anime';

  // Eye & brow geometry by emotion
  const eyeScaleY = isBlinking ? 0.08 : emotion === 'shocked' ? 1.24 : emotion === 'deadpan' || emotion === 'smug' ? 0.72 : 1.0;
  const browTiltL =
    emotion === 'angry' || emotion === 'determined'
      ? 18
      : emotion === 'shocked' || emotion === 'awkward'
      ? -15
      : emotion === 'smug'
      ? -8
      : 0;
  const browTiltR =
    emotion === 'angry' || emotion === 'determined'
      ? -18
      : emotion === 'shocked' || emotion === 'awkward'
      ? 15
      : emotion === 'smug'
      ? 14
      : 0;
  const browLift = emotion === 'shocked' ? -16 : emotion === 'angry' ? 8 : 0;

  // Audio-driven lip-sync mouth openness
  const openAmt = isSpeaking ? Math.min(1, Math.max(0.08, mouthLevel)) : 0;
  const mouthH =
    openAmt > 0.14
      ? 12 + openAmt * 44
      : emotion === 'shocked'
      ? 36
      : emotion === 'laughing'
      ? 30
      : 8;
  const mouthW =
    openAmt > 0.14
      ? 48 + openAmt * 32
      : emotion === 'shocked'
      ? 36
      : emotion === 'smug' || emotion === 'laughing'
      ? 64
      : 54;

  const uid = `${member.id}-${renderType}`;

  return (
    <div
      style={{
        position: 'relative',
        width: 460,
        height: 680,
        transform: `translate(${shockedShake}px, ${(1 - enter) * 90 + breath + talkBounce}px) scale(${scale * (0.94 + enter * 0.06)})`,
        filter: isSpeaking
          ? 'drop-shadow(0 28px 42px rgba(0,0,0,0.62))'
          : 'brightness(0.86) drop-shadow(0 22px 32px rgba(0,0,0,0.52))',
      }}
    >
      <svg
        viewBox="0 0 460 680"
        style={{
          width: '100%',
          height: '100%',
          overflow: 'visible',
          transform: `scaleX(${flipX})`,
        }}
      >
        <defs>
          <radialGradient id={`skin-${uid}`} cx="38%" cy="30%" r="72%">
            <stop offset="0%" stopColor={skin} />
            <stop offset="72%" stopColor={skin} />
            <stop offset="100%" stopColor="#8f5938" />
          </radialGradient>
          <linearGradient id={`shirt-${uid}`} x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stopColor={shirtColor} />
            <stop offset="100%" stopColor="#090d16" />
          </linearGradient>
          <radialGradient id={`aura-${uid}`} cx="50%" cy="50%" r="50%">
            <stop offset="0%" stopColor={auraColor} stopOpacity="0.58" />
            <stop offset="100%" stopColor={auraColor} stopOpacity="0" />
          </radialGradient>
        </defs>

        {/* Anime/LitRPG pulsing elemental energy aura behind character */}
        {isAnime ? (
          <g>
            <ellipse
              cx="230"
              cy="340"
              rx={210 + Math.sin(frame / 6) * 14}
              ry={295 + Math.cos(frame / 7) * 16}
              fill={`url(#aura-${uid})`}
            />
            <circle
              cx="230"
              cy="330"
              r={182 + Math.sin(frame / 5) * 10}
              fill="none"
              stroke={auraColor}
              strokeWidth="6"
              strokeDasharray="32 18"
              opacity="0.72"
            />
          </g>
        ) : null}

        {/* Torso / Outfit */}
        {isBlocky ? (
          <g>
            {/* Blocky LEGO/Roblox rounded torso & arms */}
            <rect x="96" y="408" width="268" height="250" rx="34" fill={`url(#shirt-${uid})`} stroke="#0f172a" strokeWidth="8" />
            {/* Left & right blocky arms with subtle gesture lift when speaking */}
            <rect
              x="28"
              y={422 - (isSpeaking ? mouthLevel * 22 : 0)}
              width="70"
              height="185"
              rx="26"
              fill={shirtColor}
              stroke="#0f172a"
              strokeWidth="7"
              transform={`rotate(${isSpeaking ? 8 + mouthLevel * 14 : 4} 63 430)`}
            />
            <rect
              x="362"
              y={422 - (isSpeaking ? mouthLevel * 26 : 0)}
              width="70"
              height="185"
              rx="26"
              fill={shirtColor}
              stroke="#0f172a"
              strokeWidth="7"
              transform={`rotate(${isSpeaking ? -10 - mouthLevel * 16 : -4} 397 430)`}
            />
            {/* Glowing energy gauntlet for LitRPG hero */}
            {accessories.includes('gauntlet') ? (
              <rect
                x="356"
                y={535 - (isSpeaking ? mouthLevel * 24 : 0)}
                width="82"
                height="72"
                rx="16"
                fill="#0f172a"
                stroke={auraColor}
                strokeWidth="7"
              />
            ) : null}
            {/* Circular mascot emblem (@thehussworld style) */}
            {accessories.includes('logo_badge') ? (
              <g>
                <circle cx="230" cy="515" r="46" fill="#0f172a" stroke="#fde047" strokeWidth="6" />
                <circle cx="230" cy="515" r="24" fill={skin} />
              </g>
            ) : null}
            {accessories.includes('armor') ? (
              <path d="M 110 420 L 230 480 L 350 420 L 330 560 L 130 560 Z" fill="#7f1d1d" stroke="#f59e0b" strokeWidth="6" />
            ) : null}
          </g>
        ) : (
          <g>
            {/* Pixar-styled smooth curved shoulders & fitted outfit */}
            <path
              d="M 65 675 C 72 480, 128 415, 230 415 C 332 415, 388 480, 395 675 Z"
              fill={`url(#shirt-${uid})`}
              stroke="rgba(255,255,255,0.16)"
              strokeWidth="4"
            />
            {/* Collar / tie / chain accessories */}
            {accessories.includes('collar') ? (
              <path d="M 178 416 L 230 495 L 282 416 L 254 416 L 230 456 L 206 416 Z" fill="#f8fafc" />
            ) : null}
            {accessories.includes('tie') ? (
              <polygon points="218,430 242,430 250,595 230,625 210,595" fill="#0f172a" />
            ) : null}
            {accessories.includes('epaulets') ? (
              <g>
                <rect x="92" y="440" width="66" height="24" rx="6" fill="#0f172a" stroke="#facc15" strokeWidth="4" />
                <rect x="302" y="440" width="66" height="24" rx="6" fill="#0f172a" stroke="#facc15" strokeWidth="4" />
              </g>
            ) : null}
            {accessories.includes('chain') ? (
              <path d="M 178 432 Q 230 510 282 432" fill="none" stroke="#facc15" strokeWidth="9" strokeLinecap="round" />
            ) : null}
            {/* Neck */}
            <rect x="195" y="360" width="70" height="72" rx="24" fill={skin} />
          </g>
        )}

        {/* HEAD GROUP (rotates slightly with animated speech!) */}
        <g transform={`rotate(${headTilt} 230 280)`}>
          {/* Ears (Pixar mode) */}
          {!isBlocky ? (
            <g>
              <ellipse cx="106" cy="268" rx="24" ry="34" fill={skin} />
              <ellipse cx="354" cy="268" rx="24" ry="34" fill={skin} />
              {accessories.includes('earbuds') ? (
                <g>
                  <rect x="98" y="272" width="12" height="26" rx="6" fill="#ffffff" />
                  <rect x="350" y="272" width="12" height="26" rx="6" fill="#ffffff" />
                </g>
              ) : null}
            </g>
          ) : null}

          {/* Head shape: Glossy Blocky vs Sculpted Pixar */}
          {isBlocky ? (
            <g>
              <rect
                x="104"
                y="128"
                width="252"
                height="268"
                rx="52"
                fill={`url(#skin-${uid})`}
                stroke="#0f172a"
                strokeWidth="8"
              />
              {/* Glossy plastic highlight */}
              <rect x="128" y="146" width="54" height="22" rx="11" fill="#ffffff" opacity="0.34" />
            </g>
          ) : (
            <g>
              <rect x="114" y="118" width="232" height="280" rx="108" fill={`url(#skin-${uid})`} />
              {/* Warm cheek blush & sculpted nose highlight */}
              <ellipse cx="164" cy="292" rx="24" ry="12" fill="#f43f5e" opacity="0.14" />
              <ellipse cx="296" cy="292" rx="24" ry="12" fill="#f43f5e" opacity="0.14" />
              <ellipse cx="230" cy="278" rx="14" ry="18" fill="rgba(120,60,30,0.22)" />
            </g>
          )}

          {/* Hair Styles */}
          {av.hairStyle === 'curly' || av.hairStyle === 'curly_tall' ? (
            <g fill={hairColor}>
              {[130, 168, 210, 252, 294, 330].map((cx, i) => (
                <circle
                  key={i}
                  cx={cx}
                  cy={av.hairStyle === 'curly_tall' ? 116 - (i % 2) * 26 : 128 - (i % 2) * 18}
                  r={av.hairStyle === 'curly_tall' ? 46 : 38}
                />
              ))}
              <circle cx="118" cy="176" r="28" />
              <circle cx="342" cy="176" r="28" />
            </g>
          ) : av.hairStyle === 'anime_spiky' || av.hairStyle === 'crown_spiky' ? (
            <g>
              <path
                d="M 88 210 L 66 112 L 146 146 L 164 46 L 228 122 L 288 38 L 306 140 L 392 102 L 368 208 Q 230 164 88 210 Z"
                fill={hairColor}
                stroke="#0f172a"
                strokeWidth="7"
                strokeLinejoin="round"
              />
              {accessories.includes('crown') ? (
                <polygon
                  points="146,118 164,52 204,96 230,34 256,96 296,52 314,118"
                  fill="#facc15"
                  stroke="#78350f"
                  strokeWidth="6"
                />
              ) : null}
            </g>
          ) : av.hairStyle === 'spiky_block' ? (
            <path
              d="M 102 184 L 112 96 L 168 134 L 210 74 L 254 132 L 310 86 L 356 178 Q 230 154 102 184 Z"
              fill={hairColor}
              stroke="#0f172a"
              strokeWidth="7"
              strokeLinejoin="round"
            />
          ) : av.hairStyle === 'bob' ? (
            <path
              d="M 96 310 C 86 150, 140 94, 230 94 C 320 94, 374 150, 364 310 L 336 285 L 336 184 Q 230 144 124 184 L 124 285 Z"
              fill={hairColor}
            />
          ) : (
            <path
              d="M 110 198 C 110 108, 175 88, 244 92 C 318 96, 354 132, 350 198 Q 230 148 110 198 Z"
              fill={hairColor}
            />
          )}

          {/* Captain Cap / Sunglasses on head */}
          {accessories.includes('cap') ? (
            <g>
              <path d="M 102 152 Q 230 78 358 152 L 348 178 Q 230 150 112 178 Z" fill="#0f172a" stroke="#facc15" strokeWidth="5" />
              <circle cx="230" cy="134" r="14" fill="#facc15" />
            </g>
          ) : null}
          {accessories.includes('sunglasses_top') ? (
            <g transform="translate(0, -10)">
              <rect x="134" y="136" width="84" height="44" rx="14" fill="#090d16" stroke="#facc15" strokeWidth="5" />
              <rect x="242" y="136" width="84" height="44" rx="14" fill="#090d16" stroke="#facc15" strokeWidth="5" />
              <line x1="218" y1="154" x2="242" y2="154" stroke="#facc15" strokeWidth="6" />
            </g>
          ) : null}

          {/* EYES (Anime Glowing vs Glossy Pixar / Cartoon) */}
          <g transform={`translate(0, 0)`}>
            {isAnime ? (
              <>
                {[172, 288].map((ex, i) => (
                  <g key={i} transform={`translate(${ex}, 244) scale(1, ${eyeScaleY})`}>
                    <ellipse cx="0" cy="0" rx="33" ry="38" fill="#ffffff" stroke="#0f172a" strokeWidth="6" />
                    <ellipse
                      cx="0"
                      cy="3"
                      rx="22"
                      ry="27"
                      fill={av.eyeStyle === 'boss_glow' ? '#ff5500' : '#f59e0b'}
                    />
                    <circle cx="0" cy="4" r="11" fill="#0f172a" />
                    <circle cx="-8" cy="-10" r="8" fill="#ffffff" />
                    <circle cx="9" cy="10" r="4" fill="#ffffff" />
                  </g>
                ))}
              </>
            ) : (
              <>
                {[176, 284].map((ex, i) => (
                  <g key={i} transform={`translate(${ex}, 242) scale(1, ${eyeScaleY})`}>
                    <ellipse cx="0" cy="0" rx="25" ry="27" fill="#ffffff" stroke="#1e293b" strokeWidth="3.5" />
                    <circle cx={isSpeaking ? 2 : 0} cy="2" r="14" fill="#334155" />
                    <circle cx={isSpeaking ? 2 : 0} cy="2" r="8" fill="#090d16" />
                    <circle cx="-6" cy="-7" r="5.5" fill="#ffffff" />
                  </g>
                ))}
              </>
            )}
          </g>

          {/* Glasses / Oversized white shades */}
          {accessories.includes('glasses') ? (
            <g stroke="#0f172a" strokeWidth="6" fill="rgba(255,255,255,0.12)">
              <circle cx="176" cy="242" r="34" />
              <circle cx="284" cy="242" r="34" />
              <line x1="210" y1="242" x2="250" y2="242" />
            </g>
          ) : null}
          {accessories.includes('white_shades') ? (
            <g>
              <rect x="128" y="214" width="90" height="58" rx="18" fill="#0f172a" stroke="#ffffff" strokeWidth="9" />
              <rect x="242" y="214" width="90" height="58" rx="18" fill="#0f172a" stroke="#ffffff" strokeWidth="9" />
              <line x1="218" y1="238" x2="242" y2="238" stroke="#ffffff" strokeWidth="9" />
            </g>
          ) : null}

          {/* Expressive Eyebrows */}
          <rect
            x="140"
            y={192 + browLift}
            width="68"
            height="15"
            rx="7"
            fill={hairColor}
            transform={`rotate(${browTiltL} 174 ${199 + browLift})`}
          />
          <rect
            x="252"
            y={192 + browLift}
            width="68"
            height="15"
            rx="7"
            fill={hairColor}
            transform={`rotate(${browTiltR} 286 ${199 + browLift})`}
          />

          {/* Freckles / Goatee */}
          {accessories.includes('freckles') ? (
            <g fill="#9a5b32" opacity="0.7">
              <circle cx="145" cy="285" r="3.5" />
              <circle cx="158" cy="292" r="3.5" />
              <circle cx="302" cy="292" r="3.5" />
              <circle cx="315" cy="285" r="3.5" />
            </g>
          ) : null}
          {accessories.includes('goatee') ? (
            <path d="M 196 346 Q 230 398 264 346 Q 230 368 196 346 Z" fill={hairColor} opacity="0.9" />
          ) : null}

          {/* AUDIO-DRIVEN LIP-SYNC MOUTH */}
          <g transform="translate(230, 330)">
            {openAmt > 0.14 || emotion === 'shocked' || emotion === 'laughing' ? (
              <>
                <rect
                  x={-mouthW / 2}
                  y={-mouthH / 2}
                  width={mouthW}
                  height={mouthH}
                  rx={Math.min(mouthH / 2, 24)}
                  fill="#4c0519"
                  stroke="#0f172a"
                  strokeWidth="5"
                />
                {/* Upper teeth flash */}
                <rect
                  x={-mouthW / 2 + 8}
                  y={-mouthH / 2 + 3}
                  width={mouthW - 16}
                  height={Math.min(11, mouthH * 0.34)}
                  rx="4"
                  fill="#ffffff"
                />
                {/* Tongue */}
                {mouthH > 22 ? (
                  <ellipse cx="0" cy={mouthH / 2 - 7} rx={mouthW * 0.28} ry="8" fill="#fb7185" />
                ) : null}
              </>
            ) : emotion === 'smug' ? (
              <path d="M -30 4 Q 6 16 34 -8" fill="none" stroke="#1e293b" strokeWidth="7" strokeLinecap="round" />
            ) : emotion === 'angry' ? (
              <path d="M -28 8 Q 0 -10 28 8" fill="none" stroke="#1e293b" strokeWidth="7" strokeLinecap="round" />
            ) : (
              <path d="M -26 2 Q 0 6 26 2" fill="none" stroke="#1e293b" strokeWidth="6.5" strokeLinecap="round" />
            )}
          </g>

          {/* 2D Comic Reaction FX (sweat drop, anger mark, shock lines) */}
          {emotion === 'awkward' || emotion === 'shocked' ? (
            <path
              d="M 358 174 C 358 174, 382 214, 382 228 A 24 24 0 0 1 334 228 C 334 214, 358 174, 358 174 Z"
              fill="#38bdf8"
              stroke="#0f172a"
              strokeWidth="5"
              transform={`translate(0, ${Math.sin(frame / 4) * 6})`}
            />
          ) : null}
          {emotion === 'angry' ? (
            <g stroke="#ef4444" strokeWidth="8" strokeLinecap="round" transform="translate(344, 154)">
              <path d="M -14 -4 Q -4 -4 -4 -14" fill="none" />
              <path d="M 14 -4 Q 4 -4 4 -14" fill="none" />
              <path d="M -14 14 Q -4 14 -4 24" fill="none" />
              <path d="M 14 14 Q 4 14 4 24" fill="none" />
            </g>
          ) : null}
        </g>
      </svg>

      {/* Subtle speaker name pill ONLY during active speech when multiple chars exist? No — keep clean cinematic frame like @raydantoons! */}
      <div
        style={{
          position: 'absolute',
          bottom: 4,
          left: '50%',
          transform: 'translateX(-50%)',
          width: 240,
          height: 24,
          borderRadius: '50%',
          background: isSpeaking ? `${accentColor}44` : 'rgba(0,0,0,0.35)',
          filter: 'blur(10px)',
        }}
      />
    </div>
  );
};
