import { common } from '@kit.AbilityKit';
import { preferences } from '@kit.ArkData';
import { webview } from '@kit.ArkWeb';
import { hilog } from '@kit.PerformanceAnalysisKit';

const DOMAIN = 0x0000;
const TAG = 'R2S2RShell';
const STORE_NAME = 'r2s2r_shell';
const KEY_SERVER_URL = 'server_url';
const DEFAULT_SERVER_URL = 'http://192.168.1.100:8765';
const NATIVE_SCHEME = 'r2s2r-native://';
const OFFLINE_PAGE = 'resource://rawfile/offline.html';
const INPUT_ID = 'serverInput';

/**
 * JS bridge injected into the offline rawfile page so its buttons can call
 * back into the ArkTS page (window.r2s2rNative.retry() / .settings()).
 */
class ShellBridge {
  private retryHandler: () => void = () => {};
  private settingsHandler: () => void = () => {};

  setHandlers(retryHandler: () => void, settingsHandler: () => void): void {
    this.retryHandler = retryHandler;
    this.settingsHandler = settingsHandler;
  }

  retry(): void {
    this.retryHandler();
  }

  settings(): void {
    this.settingsHandler();
  }
}

/**
 * R2S2R Studio HarmonyOS NEXT shell.
 *
 * Loads the web UI served by the user's own R2S2R Studio backend. The server
 * address lives in preferences and can be edited from the collapsible native
 * address bar at the top. When the server is unreachable, a bundled rawfile
 * offline page explains how to fix it and offers retry / change-address actions.
 */
@Entry
@Component
struct Index {
  private controller: webview.WebviewController = new webview.WebviewController();
  private bridge: ShellBridge = new ShellBridge();
  private prefs: preferences.Preferences | null = null;
  private controllerReady: boolean = false;
  private serverUrl: string = DEFAULT_SERVER_URL;
  private offlineShown: boolean = false;

  @State ready: boolean = false;
  @State webSrc: string = DEFAULT_SERVER_URL;
  @State inputUrl: string = DEFAULT_SERVER_URL;
  @State barVisible: boolean = true;
  @State loading: boolean = false;
  @State progress: number = 0;
  @State offline: boolean = false;

  aboutToAppear(): void {
    this.bridge.setHandlers(
      (): void => {
        this.retryConnect();
      },
      (): void => {
        this.openSettings();
      }
    );
    this.loadSettings();
  }

  onBackPress(): boolean {
    if (this.controllerReady) {
      try {
        if (this.controller.accessBackward()) {
          this.controller.backward();
          return true;
        }
      } catch (err) {
        hilog.warn(DOMAIN, TAG, 'backward failed: %{public}s', JSON.stringify(err));
      }
    }
    return false;
  }

  private hostContext(): common.Context | undefined {
    return this.getUIContext().getHostContext();
  }

  private loadSettings(): void {
    let url: string = DEFAULT_SERVER_URL;
    try {
      const context: common.Context | undefined = this.hostContext();
      if (context !== undefined) {
        this.prefs = preferences.getPreferencesSync(context, { name: STORE_NAME });
        const saved: preferences.ValueType = this.prefs.getSync(KEY_SERVER_URL, '');
        if (typeof saved === 'string' && saved.length > 0) {
          url = saved;
        }
      }
    } catch (err) {
      hilog.warn(DOMAIN, TAG, 'load prefs failed: %{public}s', JSON.stringify(err));
    }
    this.serverUrl = url;
    this.inputUrl = url;
    this.webSrc = url;
    this.ready = true;
  }

  private saveServerUrl(url: string): void {
    try {
      if (this.prefs === null) {
        const context: common.Context | undefined = this.hostContext();
        if (context === undefined) {
          return;
        }
        this.prefs = preferences.getPreferencesSync(context, { name: STORE_NAME });
      }
      this.prefs.putSync(KEY_SERVER_URL, url);
      this.prefs.flushSync();
    } catch (err) {
      hilog.warn(DOMAIN, TAG, 'save prefs failed: %{public}s', JSON.stringify(err));
    }
  }

  private toast(message: string): void {
    try {
      this.getUIContext().getPromptAction().showToast({ message: message, duration: 2200 });
    } catch (err) {
      hilog.warn(DOMAIN, TAG, 'toast failed: %{public}s', JSON.stringify(err));
    }
  }

  private normalizeUrl(input: string): string {
    let url: string = input.trim();
    if (url.length === 0) {
      return DEFAULT_SERVER_URL;
    }
    const lower: string = url.toLowerCase();
    if (!lower.startsWith('http://') && !lower.startsWith('https://')) {
      url = 'http://' + url;
    }
    const minLen: number = url.toLowerCase().startsWith('https://') ? 9 : 8;
    while (url.length > minLen && url.endsWith('/')) {
      url = url.substring(0, url.length - 1);
    }
    return url;
  }

  private isValidServerUrl(url: string): boolean {
    const lower: string = url.toLowerCase();
    if (!lower.startsWith('http://') && !lower.startsWith('https://')) {
      return false;
    }
    const schemeEnd: number = lower.indexOf('://') + 3;
    const rest: string = url.substring(schemeEnd);
    if (rest.length === 0 || rest.startsWith('/')) {
      return false;
    }
    const hostPort: string = rest.split('/')[0];
    if (hostPort.length === 0) {
      return false;
    }
    const host: string = hostPort.split(':')[0];
    return host.length > 0;
  }

  private connect(): void {
    const url: string = this.normalizeUrl(this.inputUrl);
    if (!this.isValidServerUrl(url)) {
      this.toast('地址无效，请输入 http:// 或 https:// 开头的服务器地址');
      return;
    }
    this.inputUrl = url;
    this.serverUrl = url;
    this.saveServerUrl(url);
    this.offline = false;
    this.offlineShown = false;
    this.loading = true;
    this.progress = 0;
    this.loadServerUrl(url);
  }

  private retryConnect(): void {
    this.offline = false;
    this.offlineShown = false;
    this.loading = true;
    this.progress = 0;
    this.loadServerUrl(this.serverUrl);
  }

  private loadServerUrl(url: string): void {
    if (!this.controllerReady) {
      this.webSrc = url;
      return;
    }
    try {
      this.controller.loadUrl(url);
    } catch (err) {
      hilog.error(DOMAIN, TAG, 'loadUrl failed: %{public}s', JSON.stringify(err));
      this.loading = false;
      this.toast('页面尚未就绪，请稍后重试');
    }
  }

  private openSettings(): void {
    this.barVisible = true;
    try {
      this.getUIContext().getFocusController().requestFocus(INPUT_ID);
    } catch (err) {
      hilog.warn(DOMAIN, TAG, 'requestFocus failed: %{public}s', JSON.stringify(err));
    }
  }

  private showOfflinePage(): void {
    if (this.offlineShown) {
      return;
    }
    this.offlineShown = true;
    this.offline = true;
    this.loading = false;
    this.barVisible = true;
    const encoded: string = encodeURIComponent(this.serverUrl);
    if (this.controllerReady) {
      try {
        this.controller.loadUrl(`${OFFLINE_PAGE}?server=${encoded}`);
      } catch (err) {
        hilog.error(DOMAIN, TAG, 'load offline page failed: %{public}s', JSON.stringify(err));
      }
    }
  }

  private handleNativeAction(url: string): boolean {
    if (!url.startsWith(NATIVE_SCHEME)) {
      return false;
    }
    const action: string = url.substring(NATIVE_SCHEME.length);
    if (action.startsWith('retry')) {
      this.retryConnect();
    } else if (action.startsWith('settings')) {
      this.openSettings();
    }
    return true;
  }

  @Builder
  addressBar() {
    Row({ space: 8 }) {
      TextInput({ text: this.inputUrl, placeholder: 'http://192.168.1.100:8765' })
        .id(INPUT_ID)
        .layoutWeight(1)
        .height(38)
        .fontSize(14)
        .fontColor('#E2E8F0')
        .placeholderColor('#64748B')
        .caretColor('#38BDF8')
        .backgroundColor('#0F1A2E')
        .borderRadius(10)
        .border({ width: 1, color: this.offline ? '#F59E0B' : '#1E3A5F' })
        .padding({ left: 12, right: 12 })
        .type(InputType.Normal)
        .enterKeyType(EnterKeyType.Go)
        .onChange((value: string): void => {
          this.inputUrl = value;
        })
        .onSubmit(() => {
          this.connect();
        })

      Button('连接')
        .height(38)
        .fontSize(14)
        .fontWeight(FontWeight.Medium)
        .fontColor('#0B1220')
        .backgroundColor('#38BDF8')
        .borderRadius(10)
        .padding({ left: 14, right: 14 })
        .onClick(() => {
          this.connect();
        })

      Button('全屏')
        .height(38)
        .fontSize(14)
        .fontColor('#7DD3FC')
        .backgroundColor('#0F1A2E')
        .borderRadius(10)
        .border({ width: 1, color: '#1E3A5F' })
        .padding({ left: 12, right: 12 })
        .onClick(() => {
          this.barVisible = false;
        })
    }
    .width('100%')
    .padding({ left: 10, right: 10, top: 8, bottom: 8 })
    .backgroundColor('#0B1220')
    .alignItems(VerticalAlign.Center)
  }

  build() {
    Stack({ alignContent: Alignment.TopEnd }) {
      Column() {
        if (this.barVisible) {
          this.addressBar()
        }
        if (this.loading) {
          Progress({ value: this.progress, total: 100, type: ProgressType.Linear })
            .width('100%')
            .height(2)
            .color('#38BDF8')
            .backgroundColor('#0F1A2E')
        }
        if (this.ready) {
          Web({ src: this.webSrc, controller: this.controller })
            .width('100%')
            .layoutWeight(1)
            .javaScriptAccess(true)
            .domStorageAccess(true)
            .fileAccess(true)
            .databaseAccess(true)
            .mixedMode(MixedMode.All)
            .javaScriptProxy({
              object: this.bridge,
              name: 'r2s2rNative',
              methodList: ['retry', 'settings'],
              controller: this.controller
            })
            .onControllerAttached(() => {
              this.controllerReady = true;
            })
            .onPageBegin((event: OnPageBeginEvent) => {
              const url: string = event.url;
              if (!url.startsWith(NATIVE_SCHEME)) {
                this.loading = true;
                if (!url.startsWith('resource://')) {
                  this.offline = false;
                  this.offlineShown = false;
                }
              }
            })
            .onPageEnd((event: OnPageEndEvent) => {
              const url: string = event.url;
              if (!url.startsWith(NATIVE_SCHEME)) {
                this.loading = false;
              }
            })
            .onProgressChange((event: OnProgressChangeEvent) => {
              this.progress = event.newProgress;
              if (event.newProgress >= 100) {
                this.loading = false;
              }
            })
            .onErrorReceive((event: OnErrorReceiveEvent) => {
              if (event.request.isMainFrame()) {
                const failedUrl: string = event.request.getRequestUrl();
                if (!failedUrl.startsWith('resource://') && !failedUrl.startsWith(NATIVE_SCHEME)) {
                  this.showOfflinePage();
                }
              }
            })
            .onLoadIntercept((event: OnLoadInterceptEvent): boolean => {
              const url: string = event.data.getRequestUrl();
              return this.handleNativeAction(url);
            })
        } else {
          Column({ space: 12 }) {
            LoadingProgress()
              .width(36)
              .height(36)
              .color('#38BDF8')
            Text('正在读取服务器配置…')
              .fontSize(14)
              .fontColor('#94A3B8')
          }
          .width('100%')
          .layoutWeight(1)
          .justifyContent(FlexAlign.Center)
          .alignItems(HorizontalAlign.Center)
        }
      }
      .width('100%')
      .height('100%')

      if (this.ready && !this.barVisible) {
        Button('地址')
          .height(32)
          .fontSize(12)
          .fontColor('#7DD3FC')
          .backgroundColor('#0F1A2E')
          .opacity(0.92)
          .borderRadius(16)
          .border({ width: 1, color: '#1E3A5F' })
          .padding({ left: 12, right: 12 })
          .margin({ top: 8, right: 10 })
          .onClick(() => {
            this.barVisible = true;
          })
      }
    }
    .width('100%')
    .height('100%')
    .backgroundColor('#0B1220')
  }
}
