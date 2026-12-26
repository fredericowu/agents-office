// Conventional Commits, checked on pull requests by .github/workflows/commitlint.yml.
// Allowed types and the rules in force are listed in CONTRIBUTING.md.

// Dependabot copies release notes into the commit body, with lines well past 100 chars.
// Those commits are exempt from the body line-length rule only; every other rule still applies.
const isDependabot = (parsed) => /^Signed-off-by: dependabot\[bot\]/m.test(parsed.raw || "");

module.exports = {
  extends: ["@commitlint/config-conventional"],
  plugins: [
    {
      rules: {
        "body-max-line-length-unless-dependabot": (parsed, _when, value) => {
          if (isDependabot(parsed) || !parsed.body) return [true];
          const long = parsed.body.split(/\r?\n/).find((line) => line.length > value);
          return [!long, `body's lines must not be longer than ${value} characters`];
        },
      },
    },
  ],
  rules: {
    "body-max-line-length": [0],
    "body-max-line-length-unless-dependabot": [2, "always", 100],
  },
};
