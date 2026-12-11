export type TourStep = {
  id: string;
  title: string;
  body: string;
  target: string;
  action?: string;
};

export const IDEVANCE_TOUR_VERSION = 2;

export const IDEVANCE_TOUR: TourStep[] = [
  { id: "welcome", title: "Welcome to IDEVANCE", body: "IDEVANCE turns an idea, story or optional movie clip into a playable game. Overview is for projects; Production is where the game is made.", target: '[data-tour="workspace-home"]' },
  { id: "connect", title: "Connect your PC", body: "Media inspection, Blender generation and Godot builds run on your computer through the Local Agent. Review the hardware checks and explicitly connect this PC.", target: '[data-tour="connect-pc"] .button.primary' },
  { id: "project", title: "Create your project", body: "Give the game a name and create a local project workspace. Your project files are created on this computer.", target: '[data-tour="new-project"]' },
  { id: "production", title: "Open Production", body: "Production contains the story editor, optional movie upload, review-gated stages and Asset Collection Center.", target: '[data-tour="production-nav"]' },
  { id: "video", title: "Add an optional movie clip", body: "Choose a movie only when you want movie-first or guided creation. The file is sent to the paired local Foundry engine, not the hosted IDEVANCE API.", target: '[data-tour="upload-video"]' },
  { id: "pipeline", title: "Follow the production stages", body: "Review each stage before approving the next one: player, environment, actors and props, audio, gameplay, then assembly and QA.", target: '[data-tour="pipeline"]' },
  { id: "preview", title: "Preview and test", body: "Open World Foundry to shape terrain, or Scene Editor to place objects. Your scene and build jobs stay on this PC.", target: '[data-tour="world-nav"]' },
  { id: "export", title: "Monetization and release", body: "Monetization settings are available for each project. The durable cloud finished-game publishing service is not enabled yet, so do not mistake a local export for a hosted release.", target: '[data-tour="monetization"]' },
  { id: "help", title: "Help and shortcuts", body: "Use Help & Shortcuts to replay this tour and review keyboard controls. You are ready to start creating.", target: '[data-tour="help-nav"]' }
];

// Backward-compatible code exports: internal imports retain their established symbols.
export const NEXORA_TOUR_VERSION = IDEVANCE_TOUR_VERSION;
export const NEXORA_TOUR = IDEVANCE_TOUR;
