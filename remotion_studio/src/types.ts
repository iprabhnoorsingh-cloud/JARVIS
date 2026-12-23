export interface WordTiming {
  text: string;
  startSec: number;
  endSec: number;
  speaker?: string;
  color?: string;
}

export type SceneKind = 'hook' | 'stat' | 'code' | 'compare' | 'steps' | 'cta';

export interface ReelScene {
  kind: SceneKind;
  startSec: number;
  endSec: number;
  badge?: string;
  headline: string;
  subtext?: string;
  statValue?: number;
  statPrefix?: string;
  statSuffix?: string;
  statLabel?: string;
  codeTitle?: string;
  codeLines?: string[];
  leftLabel?: string;
  leftItems?: string[];
  rightLabel?: string;
  rightItems?: string[];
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

// ---------------------------------------------------------------------------
// Studio v2 — Viral Character Comedy & Roblox-Anime LitRPG Types
// ---------------------------------------------------------------------------

export type AnimationStyle = 'pixar_comedy' | 'blocky_relatable' | 'roblox_litrpg';

export type CharacterEmotion =
  | 'neutral'
  | 'smug'
  | 'shocked'
  | 'angry'
  | 'laughing'
  | 'deadpan'
  | 'determined'
  | 'awkward';

export type CameraAngle =
  | 'two_shot'
  | 'close_up'
  | 'over_shoulder'
  | 'wide_reveal'
  | 'low_angle'
  | 'overhead';

export type BackdropKind =
  | 'tarmac_jet'
  | 'hangar_luxury'
  | 'city_street'
  | 'cozy_room'
  | 'cafe'
  | 'castle_courtyard'
  | 'dark_colosseum'
  | 'awakening_arena';

export interface CastAvatarSpec {
  renderType?: 'pixar' | 'blocky' | 'roblox_anime';
  skin?: string;
  hairStyle?: string;
  hairColor?: string;
  shirtColor?: string;
  accentColor?: string;
  auraColor?: string;
  accessories?: string[];
  bodyType?: string;
  eyeStyle?: string;
}

export interface CastMember {
  id: string;
  name: string;
  role?: string;
  avatar: CastAvatarSpec;
}

export interface RpgStatPopup {
  label: string;
  value: string;
  color?: string;
}

export interface AnimatedShot {
  shotId: number;
  startSec: number;
  endSec: number;
  speaker: string;
  dialogue: string;
  emotion: CharacterEmotion;
  camera: CameraAngle;
  backdrop: BackdropKind;
  characters: string[];
  sfx?: string;
  mouthLevels: number[];
  rpgStat?: RpgStatPopup;
  /** Optional Kling AI / Gemini Omni per-shot MP4 inside public/ */
  videoFile?: string;
  /** Optional Nano Banana keyframe PNG/JPG inside public/ */
  imageFile?: string;
}

export interface ViralReelProps {
  title: string;
  style: AnimationStyle;
  openingBanner?: string;
  partNumber?: number;
  audioFile?: string;
  durationInSeconds: number;
  cast: Record<string, CastMember>;
  scenes: AnimatedShot[];
  words: WordTiming[];
}
