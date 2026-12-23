import React from 'react';
import {
  AbsoluteFill,
  Audio,
  Img,
  OffthreadVideo,
  Sequence,
  interpolate,
  spring,
  staticFile,
  useCurrentFrame,
  useVideoConfig,
} from 'remotion';
import { AnimatedBackdrop } from './components/AnimatedBackdrops';
import { CharacterPuppet } from './components/CharacterPuppet';
import { RpgStatHud, ViralCaptions } from './components/ViralCaptions';
import type { AnimatedShot, CastMember, ViralReelProps } from './types';

const FALLBACK_MEMBER: CastMember = {
  id: 'hero',
  name: 'Hero',
  avatar: { renderType: 'pixar' },
};

const AnimatedShotStage: React.FC<{
  shot: AnimatedShot;
  shotIndex: number;
  styleMode: ViralReelProps['style'];
  cast: Record<string, CastMember>;
  durationInFrames: number;
}> = ({ shot, shotIndex, styleMode, cast, durationInFrames }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();

  // Real 30fps audio-amplitude lip-sync lookup
  const levels = shot.mouthLevels || [];
  const rawMouth = frame < levels.length ? Number(levels[frame] || 0) : 0;
  const mouthLevel = shot.dialogue ? rawMouth : 0;
  const isDialoguePlaying = Boolean(shot.dialogue) && mouthLevel > 0.08;

  // Dynamic camera push + micro-shake on vine_boom / angry impact!
  const zoomStart =
    shot.camera === 'close_up'
      ? 1.18
      : shot.camera === 'wide_reveal' || shot.camera === 'overhead'
      ? 0.96
      : 1.02;
  const zoomEnd =
    shot.camera === 'close_up'
      ? 1.28
      : shot.camera === 'wide_reveal'
      ? 1.06
      : 1.09;
  const camZoom = interpolate(frame, [0, Math.max(1, durationInFrames)], [zoomStart, zoomEnd], {
    extrapolateRight: 'clamp',
  });

  const hasBoom = shot.sfx === 'vine_boom' && frame < 14;
  const boomShakeX = hasBoom ? Math.sin(frame * 2.7) * (14 - frame) * 1.1 : 0;
  const boomShakeY = hasBoom ? Math.cos(frame * 3.1) * (14 - frame) * 0.9 : 0;

  // Mode 1: Real AI 3D Cinema Clip (Kling AI / Gemini Omni MP4 dropped in shots/shot_XX.mp4)
  if (shot.videoFile) {
    return (
      <AbsoluteFill style={{ overflow: 'hidden', background: '#000' }}>
        <AbsoluteFill
          style={{
            transform: `translate(${boomShakeX}px, ${boomShakeY}px) scale(${1 + (camZoom - 1) * 0.35})`,
          }}
        >
          <OffthreadVideo
            src={staticFile(shot.videoFile)}
            muted
            style={{ width: '100%', height: '100%', objectFit: 'cover' }}
          />
        </AbsoluteFill>
        <RpgStatHud stat={shot.rpgStat} durationInFrames={durationInFrames} />
      </AbsoluteFill>
    );
  }

  // Mode 1B: AI Generated Keyframe Still (Nano Banana PNG dropped in shots/shot_XX.png)
  if (shot.imageFile) {
    return (
      <AbsoluteFill style={{ overflow: 'hidden', background: '#000' }}>
        <AbsoluteFill
          style={{
            transform: `translate(${boomShakeX}px, ${boomShakeY}px) scale(${camZoom})`,
          }}
        >
          <Img
            src={staticFile(shot.imageFile)}
            style={{ width: '100%', height: '100%', objectFit: 'cover' }}
          />
        </AbsoluteFill>
        <RpgStatHud stat={shot.rpgStat} durationInFrames={durationInFrames} />
      </AbsoluteFill>
    );
  }

  // Mode 2 ($0 Local Animated Mode): Illustrated Backdrop + Animated Talking Cast Ensemble
  const charIds = (shot.characters && shot.characters.length > 0 ? shot.characters : [shot.speaker]).slice(0, 3);
  const isCloseUp = shot.camera === 'close_up' || charIds.length === 1;
  const visibleIds = isCloseUp ? [shot.speaker || charIds[0]] : charIds;

  return (
    <AbsoluteFill style={{ overflow: 'hidden', background: '#060813' }}>
      <AbsoluteFill
        style={{
          transform: `translate(${boomShakeX}px, ${boomShakeY}px) scale(${camZoom})`,
          transformOrigin: '50% 48%',
        }}
      >
        <AnimatedBackdrop backdrop={shot.backdrop} styleMode={styleMode} shotIndex={shotIndex} />

        {/* Characters Stage positioned cleanly above bottom captions */}
        <div
          style={{
            position: 'absolute',
            left: 0,
            right: 0,
            bottom: isCloseUp ? 250 : 320,
            display: 'flex',
            justifyContent: 'center',
            alignItems: 'flex-end',
            gap: visibleIds.length === 2 ? 20 : 0,
          }}
        >
          {visibleIds.map((cid, idx) => {
            const member = cast[cid] || { ...FALLBACK_MEMBER, id: cid, name: cid };
            const isSpeaker = cid === shot.speaker;
            const facing =
              visibleIds.length === 1
                ? 'front'
                : idx === 0
                ? 'right'
                : 'left';
            const puppetScale = isCloseUp ? 1.48 : visibleIds.length === 2 ? 1.06 : 0.86;
            const emotion = isSpeaker
              ? shot.emotion
              : shot.emotion === 'angry'
              ? 'deadpan'
              : shot.emotion === 'smug'
              ? 'shocked'
              : 'neutral';

            return (
              <div
                key={`${cid}-${idx}`}
                style={{
                  zIndex: isSpeaker ? 20 : 10,
                  marginLeft: visibleIds.length > 1 && idx > 0 ? -46 : 0,
                }}
              >
                <CharacterPuppet
                  member={member}
                  emotion={emotion}
                  isSpeaking={isSpeaker && isDialoguePlaying}
                  mouthLevel={isSpeaker ? mouthLevel : 0}
                  facing={facing}
                  scale={puppetScale}
                />
              </div>
            );
          })}
        </div>
      </AbsoluteFill>

      {/* Subtle cinematic top/bottom vignette for caption readability */}
      <AbsoluteFill
        style={{
          background:
            'linear-gradient(180deg, rgba(0,0,0,0.28) 0%, rgba(0,0,0,0) 22%, rgba(0,0,0,0) 62%, rgba(0,0,0,0.58) 100%)',
          pointerEvents: 'none',
        }}
      />

      <RpgStatHud stat={shot.rpgStat} durationInFrames={durationInFrames} />

      {/* Quick flash impact frame on vine_boom or level_up */}
      {(shot.sfx === 'vine_boom' || shot.sfx === 'level_up') && frame < 5 ? (
        <AbsoluteFill
          style={{
            background: shot.sfx === 'level_up' ? 'rgba(0, 240, 255, 0.22)' : 'rgba(255, 255, 255, 0.16)',
            pointerEvents: 'none',
          }}
        />
      ) : null}
    </AbsoluteFill>
  );
};

export const ViralReel: React.FC<ViralReelProps> = ({
  style = 'pixar_comedy',
  openingBanner = '',
  audioFile,
  cast,
  scenes,
  words,
}) => {
  const frame = useCurrentFrame();
  const { fps, durationInFrames } = useVideoConfig();

  // Brief opening hook stamp (first 1.6 seconds, @nateassets / Part 1 style)
  const showBanner = Boolean(openingBanner) && frame < Math.round(fps * 1.7);
  const bannerPop = spring({ frame, fps, config: { damping: 12, stiffness: 260 } });
  const bannerFade = interpolate(frame, [Math.round(fps * 1.25), Math.round(fps * 1.7)], [1, 0], {
    extrapolateLeft: 'clamp',
    extrapolateRight: 'clamp',
  });

  return (
    <AbsoluteFill style={{ background: '#05070e' }}>
      {(scenes || []).map((sc, idx) => {
        const from = Math.max(0, Math.round(sc.startSec * fps));
        const nextStart =
          idx + 1 < scenes.length
            ? Math.round(scenes[idx + 1].startSec * fps)
            : durationInFrames;
        const end = Math.min(durationInFrames, Math.max(from + 12, Math.round(sc.endSec * fps) || nextStart));
        const dur = Math.max(12, end - from);

        return (
          <Sequence key={sc.shotId || idx} from={from} durationInFrames={dur}>
            <AnimatedShotStage
              shot={sc}
              shotIndex={idx}
              styleMode={style}
              cast={cast || {}}
              durationInFrames={dur}
            />
          </Sequence>
        );
      })}

      {showBanner ? (
        <div
          style={{
            position: 'absolute',
            top: 96,
            left: 0,
            right: 0,
            display: 'flex',
            justifyContent: 'center',
            pointerEvents: 'none',
            zIndex: 50,
            opacity: Math.min(bannerPop, bannerFade),
            transform: `scale(${0.8 + bannerPop * 0.2})`,
          }}
        >
          <span
            style={{
              fontFamily: '"Arial Rounded MT Bold", "SF Pro Rounded", Arial, sans-serif',
              fontSize: 66,
              fontWeight: 900,
              letterSpacing: '0.04em',
              textTransform: 'uppercase',
              color: '#FFD60A',
              WebkitTextStroke: '11px #000000',
              paintOrder: 'stroke fill',
              textShadow: '0 8px 0 #000000, 0 14px 28px rgba(0,0,0,0.85)',
            }}
          >
            {openingBanner}
          </span>
        </div>
      ) : null}

      <ViralCaptions words={words || []} styleMode={style} />

      {audioFile ? <Audio src={staticFile(audioFile)} /> : null}
    </AbsoluteFill>
  );
};
