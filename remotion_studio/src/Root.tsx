import React from 'react';
import { Composition } from 'remotion';
import { JarvisReel } from './JarvisReel';
import type { ReelProps } from './types';

const DEFAULT_PROPS: ReelProps = {
  title: 'Zero Video Tokens — Code-to-Video with JARVIS',
  channelTag: 'J.A.R.V.I.S STUDIO',
  theme: 'cyber',
  accentColor: '#38bdf8',
  durationInSeconds: 18,
  scenes: [
    {
      kind: 'hook',
      startSec: 0,
      endSec: 4,
      badge: 'ZERO VIDEO TOKENS',
      headline: 'Every Frame of This Video Is Pure Code.',
      subtext: 'No paid video APIs. No subscriptions. 100% React + Remotion.',
    },
    {
      kind: 'code',
      startSec: 4,
      endSec: 10,
      badge: 'REACT + REMOTION',
      headline: 'Motion Graphics Compiled Like Software',
      codeTitle: 'JarvisReel.tsx',
      codeLines: [
        'const pop = spring({ frame, fps });',
        '<Sequence from={0} durationInFrames={120}>',
        '  <KineticCaptions words={neuralTTS} />',
        '</Sequence>',
      ],
    },
    {
      kind: 'stat',
      startSec: 10,
      endSec: 14,
      badge: 'DAILY COST',
      headline: 'Cost Per YouTube Short',
      statPrefix: '$',
      statValue: 0,
      statLabel: 'Per Reel — Unlimited Local Renders',
    },
    {
      kind: 'cta',
      startSec: 14,
      endSec: 18,
      badge: 'AUTOMATED PIPELINE',
      headline: '1–2 Studio Reels Every Single Day.',
      subtext: 'Follow to Build Yours',
    },
  ],
  words: [],
};

export const RemotionRoot: React.FC = () => {
  return (
    <Composition
      id="JarvisReel"
      component={JarvisReel as unknown as React.FC<Record<string, unknown>>}
      width={1080}
      height={1920}
      fps={30}
      durationInFrames={30 * 18}
      defaultProps={DEFAULT_PROPS as unknown as Record<string, unknown>}
      calculateMetadata={({ props }) => {
        const p = props as unknown as ReelProps;
        const sec = Math.max(4, Math.min(60, Number(p?.durationInSeconds || 18)));
        return {
          durationInFrames: Math.ceil(sec * 30),
        };
      }}
    />
  );
};
