const rspack = require("@rspack/core")

module.exports = (env, argv) => {
  const {
    base,
    devServer,
    assetRule,
    sassRule,
    postcssRule,
    swcWithReactRule,
    cssExtractPlugin,
    htmlSingleChunkPlugin,
    truthy,
  } = require("./rspack.library.js")(argv.mode === "production")

  return {
    ...base,
    entry: {
      main: "./main.js",
      timer: "./timer/index.js",
      absences: "./absences/index.js",
      planning: "./planning/index.js",
    },
    devServer: devServer({ backendPort: env.backend }),
    module: {
      rules: [assetRule(), postcssRule(), sassRule(), swcWithReactRule()],
    },
    plugins: truthy(
      cssExtractPlugin(),
      htmlSingleChunkPlugin("main"),
      htmlSingleChunkPlugin("timer"),
      htmlSingleChunkPlugin("absences"),
      htmlSingleChunkPlugin("planning"),
      new rspack.DefinePlugin({
        "process.env.DRAGGABLE_DEBUG": JSON.stringify(false),
      }),
    ),
  }
}
