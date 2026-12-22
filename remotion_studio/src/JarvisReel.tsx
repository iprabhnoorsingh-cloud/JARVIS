import React from 'react';
import { AbsoluteFill, Audio, Sequence, staticFile, useVideoConfig } from 'remotion';
import { KineticCaptions } from './components/KineticCaptions';
import { MotionBackground } from './components/MotionBackground';
import { SceneRenderer } from './components/SceneTemplates';
import type { ReelProps } from './types';

export const JarvisReel: React.FC<ReelProps> = ({
  channelTag = 'J.A.R.V.I.S',
  theme = 'cyber',
  accentColor = '#38bdf8',
  audioFile,
  scenes,
  words,
}) => {
  const { fps, durationInFrames } = useVideoConfig();

  return (
    <AbsoluteFill
      style={{
        fontFamily:
          '-apple-system, BlinkMacSystemFont, "SF Pro Display", "Helvetica Neue", Arial, sans-serif',
      }}
    >
      <MotionBackground theme={theme} accentColor={accentColor} channelTag={channelTag} />

      {scenes.map((sc, idx) => {
        const from = Math.max(0, Math.round(sc.startSec * fps));
        const nextStart =
          idx + 1 < scenes.length
            ? Math.round(scenes[idx + 1].startSec * fps)
            : durationInFrames;
        const explicitEnd = Math.round(sc.endSec * fps);
        const end = Math.min(durationInFrames, Math.max(from + 15, explicitEnd || nextStart));
        const dur = Math.max(15, end - from);

        return (
          <Sequence key={idx} from={from} durationInFrames={dur}>
            <SceneRenderer scene={sc} accent={accentColor} durationInFrames={dur} />
          </Sequence>
        );
      })}

      <KineticCaptions words={words} accentColor={accentColor} />

      {audioFile ? <Audio src={staticFile(audioFile)} /> : null}
    </AbsoluteFill>
  );
};
