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
    // rspack serve compiles dynamic imports lazily, but its requests to
    // /_rspack/lazy/trigger end up in Django (the proxy takes everything)
    lazyCompilation: false,
    devServer: devServer({ backendPort: env.backend }),
    module: {
      rules: [assetRule(), postcssRule(), sassRule(), swcWithReactRule()],
    },
    plugins: truthy(
      cssExtractPlugin(),
      htmlSingleChunkPlugin("main"),
      new rspack.DefinePlugin({
        "process.env.DRAGGABLE_DEBUG": JSON.stringify(false),
      }),
    ),
  }
}
