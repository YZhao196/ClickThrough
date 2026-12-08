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

module.exports = {
  appId: "com.clickthrough.desktop",
  productName: "ClickThrough",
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
  win: {
    target: ["nsis"],
    icon: "build/icon.ico",
    extraResources: [
      {
        from: "python-dist",
        to: "python",
      },
    ],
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
  },
  linux: {
    target: ["AppImage", "deb"],
    icon: "build/icon.png",
    category: "Development",
  },
};
