import React from "react";
import { Composition, registerRoot } from "remotion";
import { TOTAL, Video, type VideoProps } from "./Video";

const defaults: VideoProps = { voiceover: "", voiceoverVolume: 1 };

// Props: voiceover = an audio file in public/ (empty = captions only, no sound).
const Root: React.FC = () =>
  React.createElement(Composition as React.FC<Record<string, unknown>>, {
    id: "KindRedAWS",
    component: Video,
    durationInFrames: TOTAL,
    fps: 30,
    width: 1920,
    height: 1080,
    defaultProps: defaults,
  });

registerRoot(Root);
