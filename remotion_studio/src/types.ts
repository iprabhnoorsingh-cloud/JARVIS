export interface WordTiming {
  text: string;
  startSec: number;
  endSec: number;
}

export type SceneKind = 'hook' | 'stat' | 'code' | 'compare' | 'steps' | 'cta';

export interface ReelScene {
  kind: SceneKind;
  startSec: number;
  endSec: number;
  badge?: string;
  headline: string;
  subtext?: string;
  /** For 'stat' scene */
  statValue?: number;
  statPrefix?: string;
  statSuffix?: string;
  statLabel?: string;
  /** For 'code' scene */
  codeTitle?: string;
  codeLines?: string[];
  /** For 'compare' scene */
  leftLabel?: string;
  leftItems?: string[];
  rightLabel?: string;
  rightItems?: string[];
  /** For 'steps' scene */
  bullets?: string[];
}

export interface ReelProps {
  title: string;
  channelTag?: string;
  theme?: 'cyber' | 'obsidian' | 'emerald' | 'sunset';
  accentColor?: string;
  audioFile?: string;
  durationInSeconds: number;
  scenes: ReelScene[];
  words: WordTiming[];
}
