package com.r2s2r.studio;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Bundle;
import android.text.InputType;
import android.text.TextUtils;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.Menu;
import android.view.MenuItem;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;

import java.net.URLEncoder;
import java.util.Locale;

/**
 * Native WebView shell for R2S2R Studio.
 *
 * The shell loads the R2S2R Studio web UI served by the user's own backend
 * (same-origin page, so the frontend talks to its API without any CORS setup).
 * The server address is entered once, persisted in SharedPreferences, and can
 * be changed at any time from the floating settings button or the hardware
 * menu key. When the server is unreachable, a local offline page (assets)
 * explains how to fix it and offers retry / change-address actions.
 */
public class MainActivity extends Activity {

    public static final String PREFS_NAME = "r2s2r_shell";
    public static final String KEY_SERVER_URL = "server_url";
    public static final String DEFAULT_SERVER_URL = "http://192.168.1.100:8765";

    private static final String NATIVE_SCHEME = "r2s2r-native://";
    private static final String OFFLINE_ASSET = "file:///android_asset/offline.html";
    private static final int MENU_SETTINGS = 1;

    private WebView webView;
    private ProgressBar progressBar;
    private SharedPreferences prefs;
    private String currentUrl = DEFAULT_SERVER_URL;
    private boolean offlineShown = false;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        prefs = getSharedPreferences(PREFS_NAME, MODE_PRIVATE);
        String saved = prefs.getString(KEY_SERVER_URL, "");
        boolean hasSaved = !TextUtils.isEmpty(saved);
        currentUrl = hasSaved ? saved : DEFAULT_SERVER_URL;

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.rgb(11, 18, 32));

        webView = new WebView(this);
        webView.setLayoutParams(new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        root.addView(webView);

        progressBar = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        FrameLayout.LayoutParams progressLp = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(3));
        progressLp.gravity = Gravity.TOP;
        progressBar.setLayoutParams(progressLp);
        progressBar.setMax(100);
        progressBar.setVisibility(View.GONE);
        root.addView(progressBar);

        TextView settingsButton = new TextView(this);
        settingsButton.setText("\u2699");
        settingsButton.setTextSize(TypedValue.COMPLEX_UNIT_SP, 20);
        settingsButton.setTextColor(Color.WHITE);
        settingsButton.setGravity(Gravity.CENTER);
        settingsButton.setContentDescription(getString(R.string.settings_button));
        settingsButton.setElevation(dp(6));
        GradientDrawable buttonBg = new GradientDrawable();
        buttonBg.setShape(GradientDrawable.OVAL);
        buttonBg.setColor(Color.argb(180, 15, 23, 42));
        buttonBg.setStroke(dp(1), Color.argb(140, 56, 189, 248));
        settingsButton.setBackground(buttonBg);
        FrameLayout.LayoutParams settingsLp = new FrameLayout.LayoutParams(dp(44), dp(44));
        settingsLp.gravity = Gravity.TOP | Gravity.END;
        settingsLp.setMargins(0, dp(10), dp(10), 0);
        root.addView(settingsButton, settingsLp);
        settingsButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                showServerDialog(false);
            }
        });

        setContentView(root);
        setupWebView();

        if (hasSaved) {
            loadServerUrl(currentUrl);
        } else {
            showServerDialog(true);
        }
    }

    private void setupWebView() {
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
        settings.setAllowFileAccess(true);
        settings.setAllowContentAccess(true);
        settings.setLoadsImagesAutomatically(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setUseWideViewPort(true);
        settings.setLoadWithOverviewMode(true);
        settings.setSupportZoom(false);
        settings.setBuiltInZoomControls(false);
        settings.setDisplayZoomControls(false);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);
        settings.setUserAgentString(settings.getUserAgentString() + " R2S2RStudioAndroidShell/1.0.0");

        webView.setBackgroundColor(Color.rgb(11, 18, 32));
        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                if (newProgress >= 100) {
                    progressBar.setVisibility(View.GONE);
                } else {
                    progressBar.setVisibility(View.VISIBLE);
                    progressBar.setProgress(newProgress);
                }
            }
        });
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                return handleUrl(request.getUrl() == null ? null : request.getUrl().toString());
            }

            @Override
            public void onPageStarted(WebView view, String url, Bitmap favicon) {
                if (url != null && !url.startsWith(OFFLINE_ASSET)) {
                    offlineShown = false;
                }
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request != null && request.isForMainFrame()) {
                    String failedUrl = request.getUrl() == null ? "" : request.getUrl().toString();
                    if (!failedUrl.startsWith(OFFLINE_ASSET) && !failedUrl.startsWith(NATIVE_SCHEME)) {
                        showOfflinePage();
                    }
                }
            }
        });
    }

    private boolean handleUrl(String url) {
        if (url == null) {
            return false;
        }
        if (url.startsWith(NATIVE_SCHEME)) {
            String action = url.substring(NATIVE_SCHEME.length());
            if (action.startsWith("retry")) {
                loadServerUrl(currentUrl);
            } else if (action.startsWith("settings")) {
                showServerDialog(false);
            }
            return true;
        }
        Uri uri = Uri.parse(url);
        String scheme = uri.getScheme();
        if (scheme == null) {
            return false;
        }
        scheme = scheme.toLowerCase(Locale.US);
        if (scheme.equals("http") || scheme.equals("https") || scheme.equals("file")
                || scheme.equals("about") || scheme.equals("data")) {
            return false;
        }
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, uri));
        } catch (Exception ignored) {
            // No handler installed for this scheme: stay on the current page.
        }
        return true;
    }

    private void loadServerUrl(String url) {
        currentUrl = normalizeUrl(url);
        offlineShown = false;
        progressBar.setVisibility(View.VISIBLE);
        webView.loadUrl(currentUrl);
    }

    private void showOfflinePage() {
        if (offlineShown) {
            return;
        }
        offlineShown = true;
        progressBar.setVisibility(View.GONE);
        String encoded;
        try {
            encoded = URLEncoder.encode(currentUrl, "UTF-8");
        } catch (Exception e) {
            encoded = "";
        }
        webView.loadUrl(OFFLINE_ASSET + "?server=" + encoded);
    }

    private String normalizeUrl(String input) {
        String url = input == null ? "" : input.trim();
        if (url.isEmpty()) {
            return DEFAULT_SERVER_URL;
        }
        String lower = url.toLowerCase(Locale.US);
        if (!lower.startsWith("http://") && !lower.startsWith("https://")) {
            url = "http://" + url;
        }
        int minLength = url.toLowerCase(Locale.US).startsWith("https://") ? 9 : 8;
        while (url.length() > minLength && url.endsWith("/")) {
            url = url.substring(0, url.length() - 1);
        }
        return url;
    }

    private boolean isValidServerUrl(String url) {
        try {
            Uri uri = Uri.parse(url);
            String scheme = uri.getScheme();
            if (scheme == null) {
                return false;
            }
            scheme = scheme.toLowerCase(Locale.US);
            if (!scheme.equals("http") && !scheme.equals("https")) {
                return false;
            }
            String host = uri.getHost();
            return host != null && !host.isEmpty();
        } catch (Exception e) {
            return false;
        }
    }

    private void showServerDialog(final boolean firstRun) {
        final EditText input = new EditText(this);
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        input.setSingleLine(true);
        input.setHint(DEFAULT_SERVER_URL);
        input.setSelectAllOnFocus(true);
        input.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        String saved = prefs.getString(KEY_SERVER_URL, "");
        if (!TextUtils.isEmpty(saved)) {
            input.setText(saved);
            input.setSelection(input.getText().length());
        }

        LinearLayout container = new LinearLayout(this);
        container.setOrientation(LinearLayout.VERTICAL);
        int padH = dp(24);
        container.setPadding(padH, dp(8), padH, 0);

        TextView hint = new TextView(this);
        hint.setText(R.string.server_dialog_hint);
        hint.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        hint.setTextColor(Color.rgb(71, 85, 105));
        container.addView(hint);
        LinearLayout.LayoutParams inputLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        inputLp.topMargin = dp(12);
        container.addView(input, inputLp);

        AlertDialog.Builder builder = new AlertDialog.Builder(this)
                .setTitle(R.string.server_dialog_title)
                .setView(container)
                .setPositiveButton(R.string.connect_button, null);
        if (firstRun) {
            builder.setCancelable(false);
            builder.setNegativeButton(R.string.exit_button, new DialogInterface.OnClickListener() {
                @Override
                public void onClick(DialogInterface dialog, int which) {
                    finish();
                }
            });
        } else {
            builder.setNegativeButton(R.string.cancel_button, null);
        }

        final AlertDialog dialog = builder.create();
        dialog.setOnShowListener(new DialogInterface.OnShowListener() {
            @Override
            public void onShow(DialogInterface d) {
                dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(new View.OnClickListener() {
                    @Override
                    public void onClick(View v) {
                        String url = normalizeUrl(input.getText().toString());
                        if (!isValidServerUrl(url)) {
                            input.setError(getString(R.string.invalid_url_error));
                            return;
                        }
                        prefs.edit().putString(KEY_SERVER_URL, url).apply();
                        input.setText(url);
                        dialog.dismiss();
                        loadServerUrl(url);
                    }
                });
            }
        });
        dialog.setOnDismissListener(new DialogInterface.OnDismissListener() {
            @Override
            public void onDismiss(DialogInterface d) {
                if (firstRun && TextUtils.isEmpty(prefs.getString(KEY_SERVER_URL, "")) && !isFinishing()) {
                    finish();
                }
            }
        });
        dialog.show();
        input.requestFocus();
        if (dialog.getWindow() != null) {
            dialog.getWindow().setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_STATE_ALWAYS_VISIBLE);
        }
    }

    @Override
    public boolean onCreateOptionsMenu(Menu menu) {
        menu.add(0, MENU_SETTINGS, 0, R.string.settings_button);
        return true;
    }

    @Override
    public boolean onOptionsItemSelected(MenuItem item) {
        if (item.getItemId() == MENU_SETTINGS) {
            showServerDialog(false);
            return true;
        }
        return super.onOptionsItemSelected(item);
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_MENU) {
            showServerDialog(false);
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    @Override
    public void onBackPressed() {
        if (webView != null && webView.canGoBack()) {
            webView.goBack();
            return;
        }
        super.onBackPressed();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (webView != null) {
            webView.onResume();
        }
    }

    @Override
    protected void onPause() {
        if (webView != null) {
            webView.onPause();
        }
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        if (webView != null) {
            webView.stopLoading();
            webView.setWebChromeClient(null);
            webView.setWebViewClient(null);
            webView.loadUrl("about:blank");
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }
}
