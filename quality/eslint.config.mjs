export default [{
  linterOptions: { noInlineConfig: true },
  rules: {
    complexity: ["error", 12],
    "no-constant-condition": "error",
    "no-empty": "error",
    "no-unreachable": "error",
    "no-unused-vars": ["error", { args: "none" }],
    "no-useless-catch": "error",
    "no-var": "error",
  },
}];
