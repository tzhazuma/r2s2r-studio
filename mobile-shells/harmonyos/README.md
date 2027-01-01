# R2S2R Studio · HarmonyOS NEXT 壳（ArkTS `Web` 组件）

用 ArkTS / ArkUI `Web` 组件加载你自己服务器上的 R2S2R Studio 网页（网页与 API 由同一个后端同源提供，无需跨域配置）。
本目录只包含干净的工程模板与构建脚本，不含任何签名证书、密码、`local.properties` 或个人路径。

- 应用名：`R2S2R Studio`
- 模板 `bundleName`：`com.r2s2r.studio`
- 模板版本：`versionName 1.0.0` / `versionCode 1000000`
- SDK：`compileSdkVersion` / `targetSdkVersion` 26.0.0（HarmonyOS 26），`compatibleSdkVersion` 5.0.5(17)
- 模块：Stage 模型，`entry` 为 HAP；权限仅 `ohos.permission.INTERNET`

## 功能

- 启动后自动加载 `preferences`（`r2s2r_shell` / `server_url`）中保存的服务器地址，首次默认 `http://192.168.1.100:8765`。
- 顶部原生地址栏：`TextInput` 输入服务器地址 + 「连接」按钮 + 「全屏」按钮（折叠地址栏）。
  折叠后右上角有悬浮「地址」按钮，可重新展开地址栏。
- `Web` 组件开启：`javaScriptAccess(true)`、`domStorageAccess(true)`、`fileAccess(true)`、
  `databaseAccess(true)`、`mixedMode(MixedMode.All)`。
- 地址保存：点击「连接」后写入 `@ohos.data.preferences` 并立即跳转。
- 返回手势/返回键：优先回退 Web 历史（`accessBackward()` / `backward()`），无历史时交给系统。
- 连接失败（主框架 `onErrorReceive`）：加载内置离线页 `resources/rawfile/offline.html`（中文排查步骤），
  页内「重新连接 / 修改服务器地址」通过 `javascriptProxy`（`window.r2s2rNative.retry()/settings()`）回调原生页面，
  同时兼容 `r2s2r-native://retry`、`r2s2r-native://settings` 自定义协议的 `onLoadIntercept` 拦截。
- 明文 HTTP：`resources/base/profile/network_config.json` 中设置
  `base-config.cleartextTrafficPermitted: true` 与 `component-config.ArkWeb: true`
  （官方字段；ArkWeb 自 API 20 起默认禁止明文 HTTP，必须显式开启，否则 `http://` 局域网地址会被拦截）。
- 图标：AppScope / entry 均为分层图标（`background.png` + `foreground.png` + `layered_image.json`），
  由 `frontend/public/icon-512.png` 生成（背景 `#0B1220`、前景 `#38BDF8`）。

## 目录结构

```
harmonyos/
├─ AppScope/
│  ├─ app.json5                      应用级配置（bundleName / 版本 / 图标 / 标签）
│  └─ resources/base/                app_name、分层图标
├─ build-profile.json5               干净模板：signingConfigs 为空；SDK 26.0.0 / 兼容 5.0.5(17)
├─ hvigorfile.ts                     appTasks
├─ oh-package.json5                  modelVersion 26.0.0，无第三方依赖
├─ hvigor/hvigor-config.json5
├─ build_harmonyos.py                一键构建脚本（复制到临时目录 + 可选注入本机签名 + hvigor）
├─ README.md
└─ entry/
   ├─ build-profile.json5            apiType stageMode
   ├─ hvigorfile.ts                  hapTasks
   ├─ oh-package.json5
   ├─ obfuscation-rules.txt
   └─ src/main/
      ├─ module.json5                EntryAbility、INTERNET 权限、桌面入口 skills
      ├─ ets/entryability/EntryAbility.ets
      ├─ ets/pages/Index.ets         地址栏 + Web 组件 + 离线处理
      └─ resources/
         ├─ base/element/            string.json / color.json
         ├─ base/media/              background.png / foreground.png / layered_image.json / startIcon.png
         ├─ base/profile/            main_pages.json / network_config.json
         └─ rawfile/offline.html     离线兜底页（中文说明 + 重试/改地址按钮）
```

## 构建方式 A：DevEco Studio（推荐给普通用户）

1. 用 DevEco Studio 26 打开本 `harmonyos/` 目录，等待 Sync 完成。
2. `File > Project Structure > Signing Configs`，勾选 **Automatically generate signature**（需登录华为开发者账号并连接调试设备）。
   若希望使用自己的包名，把 `AppScope/app.json5` 的 `bundleName` 改成 `com.r2s2r.studio`（模板默认值）后再自动签名即可。
3. `Build > Build Hap(s)/APP(s) > Build Hap(s)`。
4. 产物位于 `entry/build/default/outputs/default/entry-default-signed.hap`，可用 `hdc install <hap>` 安装到已授权调试的设备。

> **调试签名的重要前提**：DevEco 自动生成的调试 `.p7b` profile（debug 类型）会**绑定 developer 账号与白名单调试设备 UDID**
> （`debug-info.device-ids`）。用某个 `.p7b` 签出的 HAP 只能安装到该 profile 白名单内的设备；
> 换设备或换账号时，需要重新自动签名生成新的 profile。profile 里还写死了 `bundle-name`，
> 应用 `bundleName` 必须与 profile 的 `bundle-name` 完全一致，否则设备安装时会拒绝（签名/包名校验失败）。

## 构建方式 B：命令行 `build_harmonyos.py`

脚本把干净模板复制到系统临时目录后再编译，真实签名配置只存在于临时目录，不会污染仓库。

```bash
# 1) 未签名构建（无需任何签名材料）
python build_harmonyos.py --unsigned --out dist/R2S2R-Studio-1.0.0-HarmonyOS-arm64-unsigned.hap

# 2) 使用本机 DevEco 自动签名材料签名构建
#    --signing-profile 指向任意一个本机含 app.signingConfigs 的 build-profile.json5
#    （例如 %USERPROFILE%\.ohos\config 配对材料所在的本机工程），
#    脚本只读取其中的签名配置，不打印密码。
python build_harmonyos.py --signing-profile /path/to/local/build-profile.json5 --out dist/R2S2R-Studio-1.0.0-HarmonyOS-arm64.hap

# 3) 或者用环境变量提供签名材料
set R2S2R_HOS_STORE_FILE=...
set R2S2R_HOS_STORE_PASSWORD=...
set R2S2R_HOS_KEY_ALIAS=debugKey
set R2S2R_HOS_KEY_PASSWORD=...
set R2S2R_HOS_CERT_PATH=...
set R2S2R_HOS_PROFILE=...
python build_harmonyos.py --out dist/R2S2R-Studio-1.0.0-HarmonyOS-arm64.hap
```

说明：

- 脚本自动定位 DevEco Studio（`DEVECO_HOME` 或 `--deveco-home`，默认常见安装路径），并调用其自带的
  `tools/node/node` + `tools/hvigor/bin/hvigorw.js` 执行：
  `node hvigorw.js --mode module -p module=entry@default -p product=default -p buildMode=debug assembleHap --no-daemon`。
- 使用已有 `.p7b` profile 签名时，脚本会从 `.p7b` 中读取 `"bundle-name"`，在**临时目录**中把 `AppScope/app.json5`
  的 `bundleName` 改成该值（保证与 profile 匹配、设备可安装）；仓库模板文件保持 `com.r2s2r.studio`。
  也可以用 `--bundle-name <name>` 显式指定。
- 签名完成后脚本用 `hap-sign-tool.jar verify-app` 校验签名块，并检查 HAP 内包含 `module.json`、`ets/modules.abc`、
  `resources.index` 与 `rawfile/offline.html`。
- 签名密码只通过本机文件/环境变量在进程内交给 hvigor，脚本输出中密码始终以 `***` 表示。

## 在真机上安装的前提

1. 设备为 HarmonyOS NEXT（HarmonyOS 5.0.5 / API 17 及以上），已开启开发者模式与 USB 调试。
2. HAP 必须已签名，且满足以下任一条件：
   - 使用 DevEco“自动签名”生成的 debug profile，且**当前设备 UDID 在该 profile 的调试设备白名单内**、包名与 profile 的 `bundle-name` 一致；
   - 或使用华为 AppGallery Connect 正式发布证书 + release profile（需上架或手动配置）。
3. 安装命令：`hdc install <path-to-hap>`（或 DevEco Studio 点 Run）。
4. 手机与运行 R2S2R Studio 后端的电脑处于同一局域网，并在应用顶部地址栏填入 `http://<电脑IP>:8765`。

## 已知限制

- 网页端依赖远端服务器；没有服务器时只显示离线说明页。
- 未使用 AGC 发布证书，本仓库不携带任何签名材料。
- 仅提供 `entry` 一个 HAP 模块（Stage 模型）。
