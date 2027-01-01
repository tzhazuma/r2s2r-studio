# R2S2R Studio · Android 原生 WebView 壳（纯 Java）

用原生 `WebView` 加载你自己服务器上的 R2S2R Studio 网页（网页与 API 由同一后端同源提供，前端零跨域问题）。
纯 Java 源码，**不依赖 Gradle、Kotlin 或 AndroidX**，直接调用 Android SDK build-tools
（`aapt2` → `javac` → `d8` → `zipalign` → `apksigner`）即可编出 APK。

- 应用名：`R2S2R Studio`
- 包名：`com.r2s2r.studio`
- `minSdk 24`（Android 7.0）/ `targetSdk 34`（Android 14，Android 15/16 上可正常安装，避免强制 edge-to-edge）
- 版本：`versionName 1.0.0` / `versionCode 1`
- 架构：**universal** —— 只有 Java 字节码 + DEX，不含任何 ABI 绑定的 `.so`，arm64-v8a / armeabi-v7a / x86 / x86_64 设备通用

## 功能

| 需求 | 实现 |
| --- | --- |
| 网络 | `AndroidManifest.xml` 声明 `INTERNET`（另含 `ACCESS_NETWORK_STATE`），`application` 设置 `android:usesCleartextTraffic="true"`，允许 Android 9+ 访问局域网明文 `http://` |
| 旋转不重建 WebView | `MainActivity` 声明 `configChanges="orientation\|screenSize\|screenLayout\|smallestScreenSize\|keyboard\|keyboardHidden\|navigation\|uiMode\|density\|fontScale"`，`screenOrientation="unspecified"` |
| 全屏 WebView | 无 ActionBar 主题；开启 JavaScript、DOM Storage、Database、`MIXED_CONTENT_ALWAYS_ALLOW`、`fileAccess` / `contentAccess`（用于离线兜底页） |
| 首次启动输入地址 | 原生 `AlertDialog` + `EditText`（URI 键盘），默认占位 `http://192.168.1.100:8765`；地址规范化（自动补 `http://`、去尾部 `/`、校验 host）；`SharedPreferences`（`r2s2r_shell` / `server_url`）持久化；首次启动不可取消，取消即退出 |
| 随时改地址 | 右上角常驻悬浮 `⚙` 按钮 + 硬件菜单键（`KEYCODE_MENU` / `onCreateOptionsMenu`）均弹出“连接 R2S2R Studio 服务器”对话框 |
| 返回键后退 | `onBackPressed()`：`webView.canGoBack()` 时 `goBack()`，否则退出 |
| 连不上服务器 | `WebViewClient.onReceivedError`（仅主框架）加载 `assets/offline.html`：中文排查步骤（同一 Wi-Fi / 启动后端 / 防火墙 8765 / 核对 IP），“重新连接”与“修改服务器地址”按钮通过 `r2s2r-native://retry` / `r2s2r-native://settings` 自定义协议回传原生（`shouldOverrideUrlLoading` 拦截） |
| 图标 | `res/mipmap-*dpi/ic_launcher.png`（48–192px）+ API 26 自适应图标（`mipmap-anydpi-v26/ic_launcher.xml` + `ic_launcher_foreground.png` + `@color/ic_launcher_background` `#0B1220`），由 `frontend/public/icon-512.png` 生成 |
| 外部协议 | `tel:` / `mailto:` 等非 http(s)/file 协议交给系统 `ACTION_VIEW` 打开 |

## 目录结构

```
android/
├─ build_android.py                    一键构建脚本（无 Gradle、无硬编码密码）
├─ README.md
└─ app/src/main/
   ├─ AndroidManifest.xml              INTERNET / usesCleartextTraffic / configChanges / 启动入口
   ├─ java/com/r2s2r/studio/MainActivity.java
   ├─ assets/offline.html              离线兜底页（中文说明 + 重试/改地址）
   └─ res/
      ├─ mipmap-{m,h,xh,xxh,xxxh}dpi/  ic_launcher.png、ic_launcher_foreground.png
      ├─ mipmap-anydpi-v26/ic_launcher.xml
      └─ values/                       strings.xml / colors.xml / styles.xml
```

## 一键构建

需要：Python 3.8+、JDK（含 `java` / `javac` / `keytool`）、Android SDK（`platforms/android-34+` 与
`build-tools` 含 `aapt2`、`zipalign`、`lib/d8.jar`、`lib/apksigner.jar`）。

```bash
python build_android.py --out dist/R2S2R-Studio-1.0.0-Android-universal.apk
```

可选参数：

- `--sdk <dir>` / 环境变量 `ANDROID_HOME`、`ANDROID_SDK_ROOT`：Android SDK 根目录
- `--java-home <dir>` / 环境变量 `JAVA_HOME`：JDK 目录（默认也会尝试 DevEco Studio 自带 `jbr`、Android Studio `jbr` 等常见路径）
- `--build-tools <ver>` / `--platform <name>`：指定 build-tools / platform（默认取已安装的最高版本）
- `--build-dir <dir>`：中间产物目录（默认 `mobile-shells/.build/android`，已 gitignore）
- `--signing-dir <dir>`：自动生成调试 keystore 的目录（默认 `mobile-shells/.signing`，已 gitignore）

脚本流程：`aapt2 compile` → `aapt2 link` → `javac -source 8 -target 8` → 打包 `classes.jar` → `d8`（`--min-api 24`）→
把 `classes.dex` 合入 base APK → `zipalign -p -f 4` → `apksigner sign`（v1/v2/v3）→ 自动验证：

- `aapt2 dump badging` 断言包含 `package: name='com.r2s2r.studio'` 与 `launchable-activity`
- `zipalign -c -p -v 4` 校验通过
- `apksigner verify --verbose --print-certs` 校验通过

## 签名

- **默认（本地调试自签名）**：脚本首次运行会自动用 `keytool` 生成一把临时调试密钥
  `mobile-shells/.signing/debug.keystore`（PKCS12，RSA 2048，别名 `r2s2r-debug`，随机强密码），
  密码写入同目录 `signing.properties`（均在 `.gitignore` 中，权限 600）。
  源码和脚本里**不包含任何密码**；`keytool` / `apksigner` 通过环境变量读取密码，脚本日志不打印密码。
- **使用你自己的签名密钥**：
  ```bash
  set R2S2R_ANDROID_KEYSTORE=D:\keys\release.p12
  set R2S2R_ANDROID_KEYSTORE_PASS=******
  set R2S2R_ANDROID_KEY_ALIAS=my-alias
  python build_android.py --out dist/R2S2R-Studio-1.0.0-Android-universal.apk
  ```
  密码只会以环境变量方式交给 `apksigner`（`--ks-pass env:...`）。

> 自签名调试证书仅用于本地安装测试；正式分发请换成自己的发布密钥。公开仓库请勿提交 `.signing/`。

## 安装到真机

1. 手机开启“允许安装未知来源应用 / USB 调试”。
2. `adb install -r R2S2R-Studio-1.0.0-Android-universal.apk`（或把 APK 传到手机点击安装）。
3. 首次打开输入服务器地址（例如 `http://192.168.1.100:8765`），确保手机与运行后端的电脑在同一局域网；
   后端需监听 `0.0.0.0:8765`（`start_studio.bat` / `python -m uvicorn app.main:app --host 0.0.0.0 --port 8765`），
   并放行电脑防火墙的 8765 端口。
4. 之后可随时点右上角 `⚙` 修改服务器地址，按返回键逐级回退网页历史。

## 已知限制

- 壳只负责加载远端网页；后端未启动时显示离线说明页。
- 未实现文件上传/下载回调、JS 弹窗之外的 WebChrome 自定义能力与推送。
- 采用 Android 系统自带的 `android:Theme.Material.Light.NoActionBar` 主题，不引入 AndroidX/Material Components。
