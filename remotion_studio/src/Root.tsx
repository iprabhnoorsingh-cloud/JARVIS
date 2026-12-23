import React from 'react';
import { Composition } from 'remotion';
import { JarvisReel } from './JarvisReel';
import { ViralReel } from './ViralReel';
import type { ReelProps, ViralReelProps } from './types';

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
      kind: 'cta',
      startSec: 4,
      endSec: 8,
      badge: 'AUTOMATED PIPELINE',
      headline: '1–2 Studio Reels Every Single Day.',
      subtext: 'Follow to Build Yours',
    },
  ],
  words: [],
};

const DEFAULT_VIRAL_PROPS: ViralReelProps = {
  title: 'Bro Rented the Jet — JARVIS Studio v2',
  style: 'pixar_comedy',
  openingBanner: '',
  partNumber: 1,
  durationInSeconds: 12,
  cast: {
    vikram: {
      id: 'vikram',
      name: 'Vikram',
      avatar: {
        renderType: 'pixar',
        skin: '#e1ac86',
        hairStyle: 'slick_grey',
        hairColor: '#64748b',
        shirtColor: '#d6c5a3',
        accessories: ['sunglasses_top', 'chain', 'collar'],
      },
    },
    ravi: {
      id: 'ravi',
      name: 'Ravi',
      avatar: {
        renderType: 'pixar',
        skin: '#d69c72',
        hairStyle: 'curly',
        hairColor: '#1f1a18',
        shirtColor: '#151821',
        accessories: ['glasses', 'earbuds', 'chain'],
      },
    },
  },
  scenes: [
    {
      shotId: 1,
      startSec: 0,
      endSec: 4,
      speaker: 'vikram',
      dialogue: 'Get off MY plane! I paid FIFTY GRAND!',
      emotion: 'angry',
      camera: 'two_shot',
      backdrop: 'tarmac_jet',
      characters: ['vikram', 'ravi'],
      sfx: 'whoosh',
      mouthLevels: [],
    },
    {
      shotId: 2,
      startSec: 4,
      endSec: 8,
      speaker: 'ravi',
      dialogue: 'Bro... off our OWN plane?',
      emotion: 'deadpan',
      camera: 'close_up',
      backdrop: 'tarmac_jet',
      characters: ['ravi'],
      sfx: 'vine_boom',
      mouthLevels: [],
    },
  ],
  words: [],
};

export const RemotionRoot: React.FC = () => {
  return (
    <>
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
      <Composition
        id="ViralReel"
        component={ViralReel as unknown as React.FC<Record<string, unknown>>}
        width={1080}
        height={1920}
        fps={30}
        durationInFrames={30 * 24}
        defaultProps={DEFAULT_VIRAL_PROPS as unknown as Record<string, unknown>}
        calculateMetadata={({ props }) => {
          const p = props as unknown as ViralReelProps;
          const sec = Math.max(4, Math.min(130, Number(p?.durationInSeconds || 24)));
          return {
            durationInFrames: Math.ceil(sec * 30),
          };
        }}
      />
    </>
  );
};
