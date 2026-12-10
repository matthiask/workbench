const rspack = require("@rspack/core")

module.exports = (env, argv) => {
  const {
    base,
    devServer,
    assetRule,
    sassRule,
    postcssRule,
    swcWithPreactRule,
    resolvePreactAsReact,
    cssExtractPlugin,
    htmlSingleChunkPlugin,
    truthy,
  } = require("./rspack.library.js")(argv.mode === "production")

  // No core-js: SWC's usage detection polyfills Array#map as an iterator
  // helper, new Set() as the new Set methods etc., all browsers we support
  // have what the scripts use
  const swcRule = swcWithPreactRule()
  swcRule.options.env = {}

  return {
    ...base,
    // The apps use React's API through preact/compat
    ...resolvePreactAsReact(),
    // rspack serve compiles dynamic imports lazily, but its requests to
    // /_rspack/lazy/trigger end up in Django (the proxy takes everything)
    lazyCompilation: false,
    devServer: devServer({ backendPort: env.backend }),
    module: {
      rules: [assetRule(), postcssRule(), sassRule(), swcRule],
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
