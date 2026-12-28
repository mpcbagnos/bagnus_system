// Dynamic app configuration
// This ensures Android allows HTTP traffic for local development
//
// Branding:
//   Launcher / splash / favicon come from assets/app-logo.png (Bagnos MPC seal),
//   written to icon.png, adaptive-icon.png, favicon.png, and splash.png by npm run sync:icon.
//   Kiosk config → System name → assets/generated-brand-meta.json → expo.name below
//   EAS Build runs sync via eas-build-post-install (name sync is non-fatal if the API is unreachable).

const fs = require('fs');
const path = require('path');

function readGeneratedBrandName() {
  try {
    const metaPath = path.join(__dirname, 'assets', 'generated-brand-meta.json');
    if (fs.existsSync(metaPath)) {
      const j = JSON.parse(fs.readFileSync(metaPath, 'utf8'));
      const n = (j.system_name || '').trim();
      if (n) return n.slice(0, 48);
    }
  } catch (_) {
    /* keep fallback */
  }
  return 'Self Checkout';
}

module.exports = {
  expo: {
    name: readGeneratedBrandName(),
    slug: "coop-kiosk-mobile",
    version: "1.0.4",
    orientation: "portrait",
    icon: "./assets/icon.png",
    userInterfaceStyle: "light",
    splash: {
      image: "./assets/splash.png",
      resizeMode: "contain",
      backgroundColor: "#ffffff"
    },
    assetBundlePatterns: [
      "**/*"
    ],
    ios: {
      supportsTablet: true,
      bundleIdentifier: "com.coopkiosk.mobile",
      infoPlist: {
        NSCameraUsageDescription:
          "Camera access is required to scan member QR codes for fund transfers.",
        NSPhotoLibraryUsageDescription:
          "Photo library access lets you pick an image of a QR code to select a transfer recipient.",
      },
    },
    android: {
      adaptiveIcon: {
        foregroundImage: "./assets/adaptive-icon.png",
        backgroundColor: "#ffffff"
      },
      package: "com.coopkiosk.mobile",
      permissions: ["CAMERA"],
    },
    web: {
      favicon: "./assets/favicon.png"
    },
    updates: {
      url: "https://u.expo.dev/4a9bc73a-f026-4cbd-a850-2a6dccbc0222"
    },
    runtimeVersion: {
      policy: "appVersion"
    },
    plugins: [
      "expo-status-bar",
      "expo-font",
      [
        "expo-build-properties",
        {
          android: {
            // Allow HTTP for LAN fallback; production API is HTTPS Funnel.
            usesCleartextTraffic: true,
            // SDK 58 enables R8 minify by default; keep off until ProGuard rules are tuned.
            enableMinifyInReleaseBuilds: false,
          },
        },
      ],
      [
        "expo-camera",
        {
          cameraPermission:
            "Camera access is required to scan member QR codes for fund transfers.",
        },
      ],
      [
        "expo-image-picker",
        {
          photosPermission:
            "Photo library access lets you pick an image of a QR code to select a transfer recipient.",
        },
      ],
      "expo-local-authentication",
    ],
    extra: {
      // Baked into release APK — must match config.js PRODUCTION_URL / website.
      apiBaseUrl: "https://win-qlhqc77q5oc.taildf4074.ts.net",
      eas: {
        projectId: "4a9bc73a-f026-4cbd-a850-2a6dccbc0222"
      }
    }
  }
};

