# R2S2R Studio · 移动端原生壳（Android APK / HarmonyOS NEXT HAP）

本目录包含 R2S2R Studio 的两个原生 WebView 壳工程与一键构建脚本。两个壳都只加载你自己服务器上的
R2S2R Studio 网页（网页与 API 同源由后端提供），因此无需任何跨域配置；服务器地址由用户在客户端内输入并持久化保存。

| 平台 | 目录 | 技术 | 产物 |
| --- | --- | --- | --- |
| Android 7.0+ | [`android/`](android/README.md) | 纯 Java + 原生 `WebView`（无 Gradle / Kotlin / AndroidX） | `R2S2R-Studio-1.0.0-Android-universal.apk` |
| HarmonyOS NEXT（5.0.5 / API 17+） | [`harmonyos/`](harmonyos/README.md) | ArkTS + ArkUI `Web` 组件（Stage 模型，hvigor） | `R2S2R-Studio-1.0.0-HarmonyOS-arm64.hap` |

## 快速构建

```bash
# Android（aapt2 + javac + d8 + zipalign + apksigner）
cd android
python build_android.py --out ../../dist-packages/R2S2R-Studio-1.0.0-Android-universal.apk

# HarmonyOS NEXT（DevEco Studio 26 自带 node + hvigor）
cd harmonyos
python build_harmonyos.py --signing-profile /path/to/local/build-profile.json5 \
    --out ../../dist-packages/R2S2R-Studio-1.0.0-HarmonyOS-arm64.hap
```

## 安全与仓库卫生

- 本目录**不包含**任何签名密码、私钥、`.p12` / `.p7b` / `.keystore` / `.cer` 文件或本机绝对用户路径。
- `.gitignore` 排除了 `.build/`、`.signing/`、`dist/`、`**/build/`、`oh_modules/`、`.hvigor/`、`local.properties` 及常见证书后缀。
- Android 调试签名密钥由 `build_android.py` 首次运行时现场生成到 `mobile-shells/.signing/`（本地、已忽略）；
  鸿蒙签名通过 `--signing-profile` 或 `R2S2R_HOS_*` 环境变量从本机读取，构建在系统临时目录中进行。
