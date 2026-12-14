// The build configuration lives here rather than in package.json so signing can
// depend on the environment. A certificate installed in the Windows store (a
// USB token, or Certum SimplySign / SSL.com eSigner cloud signing) is selected
// by CSC_SUBJECT_NAME or CSC_SHA1; with neither set the build stays unsigned.

const certificateSha1 = process.env.CSC_SHA1;
const certificateSubjectName = process.env.CSC_SUBJECT_NAME;

const signing =
  certificateSha1 || certificateSubjectName
    ? {
        ...(certificateSha1
          ? { certificateSha1 }
          : { certificateSubjectName }),
        signingHashAlgorithms: ["sha256"],
        rfc3161TimeStampServer:
          process.env.CSC_TIMESTAMP_SERVER || "http://timestamp.digicert.com",
        ...(process.env.CSC_PUBLISHER_NAME
          ? { publisherName: process.env.CSC_PUBLISHER_NAME }
          : {}),
      }
    : null;

// macOS has no certificate store to discover an identity from in an unattended
// build, and an unsigned app does not launch on Apple Silicon at all. With no
// Developer ID supplied the build is ad-hoc signed instead: it runs, but
// Gatekeeper still asks for a right-click Open because nobody vouches for it.
const macSigning = Boolean(process.env.CSC_LINK || process.env.CSC_NAME);

module.exports = {
  appId: "com.clickthrough.desktop",
  productName: "ClickThrough",
  fileOptions: {
    files: ["main.js", "package.json", "build/icon.png"],
    extraResources: [
      {
        from: "../LICENSE",
        to: "LICENSE.txt",
      },
      {
        from: "../clickthrough",
        to: "clickthrough",
        filter: [
          "**/*",
          "!**/__pycache__/**",
          "!**/*.pyc",
          "!**/*.pyo",
        ],
      },
      {
        from: "../fixtures",
        to: "fixtures",
        filter: ["**/*"],
      },
      {
        from: "../Frontend v1.2",
        to: "frontend-v1.2",
        filter: [
          "**/*",
          "!**/screenshots/**",
          "!**/tools/**",
          "!**/README.md",
          "!**/serve.py",
          "!**/js/data.js",
        ],
      },
    ],
  },
  win: {
    target: ["nsis"],
    icon: "build/icon.ico",
    fileOptions: {
      extraResources: [
        {
          from: "python-dist",
          to: "python",
        },
      ],
    },
    ...(signing ? { sign: { type: "signtool", ...signing } } : {}),
  },
  nsis: {
    oneClick: false,
    perMachine: false,
    allowToChangeInstallationDirectory: true,
  },
  mac: {
    target: ["dmg", "zip"],
    category: "public.app-category.developer-tools",
    icon: "build/icon.png",
    // The arch suffix is what keeps an arm64 download from being mistaken for
    // the Intel one beside it on a release page.
    artifactName: "${productName}-${version}-${arch}.${ext}",
    fileOptions: {
      extraResources: [
        {
          from: "python-dist",
          to: "python",
        },
      ],
    },
    sign: {
      hardenedRuntime: true,
      // Ad-hoc signing cannot load libraries that Apple did not sign, and the
      // bundled interpreter and Playwright's driver are exactly that; the JIT
      // entitlements are the ones Electron needs to run its renderer.
      entitlements: "build/entitlements.mac.plist",
      entitlementsInherit: "build/entitlements.mac.plist",
      ...(macSigning ? {} : { identity: "-" }),
    },
  },
  linux: {
    target: ["AppImage", "deb"],
    icon: "build/icon.png",
    category: "Development",
  },
};
