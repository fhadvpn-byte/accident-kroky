package app.bayyinah.kroky;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.DownloadManager;
import android.content.ContentValues;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.print.PrintAttributes;
import android.print.PrintDocumentAdapter;
import android.print.PrintManager;
import android.provider.MediaStore;
import android.util.Base64;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.webkit.DownloadListener;
import android.webkit.GeolocationPermissions;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import androidx.core.content.FileProvider;

import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStream;
import java.util.ArrayList;
import java.util.List;

public class MainActivity extends Activity {
    private static final String APP_URL = "https://accident-kroky.streamlit.app/?embed=true";
    private static final int REQ_PERMS = 41;
    private static final int REQ_FILE = 42;
    private static final int BG = Color.parseColor("#000926");
    private static final int ACCENT = Color.parseColor("#7DD3FC");
    private static final int TEXT = Color.parseColor("#DBEAFE");
    private static final long SPLASH_SAFETY_MS = 28000L;
    private static final String READY_JS =
            "(function(){"
                    + "function ovenGone(doc){"
                    + "try{"
                    + "var t=(doc.body&&(doc.body.innerText||doc.body.textContent))||'';"
                    + "if(t.indexOf('Your app is in the oven')!==-1) return false;"
                    + "if(t.indexOf('is in the oven')!==-1) return false;"
                    + "return true;"
                    + "}catch(e){return false;}"
                    + "}"
                    + "try{"
                    + "var app=document.querySelector('[data-testid=\"stAppViewContainer\"]');"
                    + "if(!app) return false;"
                    + "var style=window.getComputedStyle(app);"
                    + "if(style && (style.display==='none'||style.visibility==='hidden')) return false;"
                    + "return ovenGone(document);"
                    + "}catch(e){return false;}"
                    + "})();";

    private FrameLayout root;
    private WebView webView;
    private WebView popupView;
    private LinearLayout splashOverlay;
    private ProgressBar splashProgress;
    private final Handler splashHandler = new Handler(Looper.getMainLooper());
    private boolean splashHidden;
    private int splashProgressValue = 5;
    private final Runnable splashProgressTick = new Runnable() {
        @Override
        public void run() {
            if (splashHidden || splashProgress == null) {
                return;
            }
            splashProgressValue = Math.min(90, splashProgressValue + Math.max(1, (90 - splashProgressValue) / 18));
            splashProgress.setProgress(splashProgressValue);
            splashHandler.postDelayed(this, 180);
        }
    };
    private final Runnable splashReadyPoll = new Runnable() {
        @Override
        public void run() {
            pollStreamlitReady();
        }
    };
    private final Runnable splashSafetyHide = new Runnable() {
        @Override
        public void run() {
            hideSplashOverlay();
        }
    };
    private ValueCallback<Uri[]> filePathCallback;
    private Uri cameraImageUri;
    private PermissionRequest pendingWebPermission;
    private GeolocationPermissions.Callback pendingGeoCallback;
    private String pendingGeoOrigin;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        getWindow().setStatusBarColor(BG);
        getWindow().setNavigationBarColor(BG);
        hideSystemUi();

        root = new FrameLayout(this);
        root.setBackgroundColor(BG);
        webView = createWebView(false);
        root.addView(webView, matchParent());
        splashOverlay = createSplashOverlay();
        root.addView(splashOverlay, matchParent());
        setContentView(root);
        startSplashProgress();

        requestRuntimePermissions();
        if (savedInstanceState != null) {
            webView.restoreState(savedInstanceState);
        } else {
            webView.loadUrl(APP_URL);
        }
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) {
            hideSystemUi();
        }
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        if (webView != null) {
            webView.saveState(outState);
        }
    }

    @Override
    public void onBackPressed() {
        if (popupView != null) {
            closePopup();
            return;
        }
        if (webView != null && webView.canGoBack()) {
            webView.goBack();
            return;
        }
        super.onBackPressed();
    }

    @Override
    protected void onDestroy() {
        splashHandler.removeCallbacksAndMessages(null);
        closePopup();
        if (webView != null) {
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }

    private LinearLayout createSplashOverlay() {
        LinearLayout overlay = new LinearLayout(this);
        overlay.setOrientation(LinearLayout.VERTICAL);
        overlay.setGravity(android.view.Gravity.CENTER);
        overlay.setBackgroundColor(BG);
        overlay.setClickable(true);
        overlay.setFocusable(true);
        int pad = dp(24);
        overlay.setPadding(pad, pad, pad, pad);

        ImageView logo = new ImageView(this);
        logo.setImageResource(R.drawable.bayyinah_splash_logo);
        logo.setAdjustViewBounds(true);
        logo.setScaleType(ImageView.ScaleType.FIT_CENTER);
        LinearLayout.LayoutParams logoLp = new LinearLayout.LayoutParams(dp(148), dp(148));
        logoLp.bottomMargin = dp(16);
        overlay.addView(logo, logoLp);

        TextView title = new TextView(this);
        title.setText("منظومة بينة");
        title.setTextColor(ACCENT);
        title.setTextSize(22);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setGravity(android.view.Gravity.CENTER);
        LinearLayout.LayoutParams titleLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
        );
        titleLp.bottomMargin = dp(8);
        overlay.addView(title, titleLp);

        TextView label = new TextView(this);
        label.setText("جاري تهيئة المنظومة...");
        label.setTextColor(TEXT);
        label.setTextSize(16);
        label.setTypeface(Typeface.DEFAULT_BOLD);
        label.setGravity(android.view.Gravity.CENTER);
        LinearLayout.LayoutParams labelLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
        );
        labelLp.bottomMargin = dp(18);
        overlay.addView(label, labelLp);

        splashProgress = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        splashProgress.setMax(100);
        splashProgress.setProgress(splashProgressValue);
        splashProgress.setProgressDrawable(getResources().getDrawable(R.drawable.splash_progress));
        LinearLayout.LayoutParams barLp = new LinearLayout.LayoutParams(dp(280), dp(10));
        overlay.addView(splashProgress, barLp);
        return overlay;
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }

    private void startSplashProgress() {
        splashHidden = false;
        splashHandler.removeCallbacks(splashProgressTick);
        splashHandler.removeCallbacks(splashReadyPoll);
        splashHandler.removeCallbacks(splashSafetyHide);
        splashHandler.post(splashProgressTick);
        splashHandler.post(splashReadyPoll);
        splashHandler.postDelayed(splashSafetyHide, SPLASH_SAFETY_MS);
    }

    private void pollStreamlitReady() {
        if (splashHidden || webView == null) {
            return;
        }
        webView.evaluateJavascript(READY_JS, new ValueCallback<String>() {
            @Override
            public void onReceiveValue(String value) {
                if ("true".equals(value)) {
                    hideSplashOverlay();
                } else if (!splashHidden) {
                    splashHandler.postDelayed(splashReadyPoll, 280);
                }
            }
        });
    }

    private void hideSplashOverlay() {
        if (splashHidden) {
            return;
        }
        splashHidden = true;
        splashHandler.removeCallbacks(splashProgressTick);
        splashHandler.removeCallbacks(splashReadyPoll);
        splashHandler.removeCallbacks(splashSafetyHide);
        if (splashProgress != null) {
            splashProgress.setProgress(100);
        }
        if (splashOverlay != null) {
            splashOverlay.animate().alpha(0f).setDuration(420).withEndAction(new Runnable() {
                @Override
                public void run() {
                    if (splashOverlay != null) {
                        splashOverlay.setVisibility(View.GONE);
                    }
                }
            }).start();
        }
    }

    private FrameLayout.LayoutParams matchParent() {
        return new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT
        );
    }

    private void hideSystemUi() {
        View decor = getWindow().getDecorView();
        decor.setSystemUiVisibility(
                View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                        | View.SYSTEM_UI_FLAG_FULLSCREEN
                        | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                        | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                        | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                        | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
        );
    }

    @SuppressLint({"SetJavaScriptEnabled", "AddJavascriptInterface"})
    private WebView createWebView(boolean popup) {
        WebView view = new WebView(this);
        view.setBackgroundColor(BG);
        WebSettings settings = view.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setLoadWithOverviewMode(true);
        settings.setUseWideViewPort(true);
        settings.setSupportZoom(true);
        settings.setBuiltInZoomControls(true);
        settings.setDisplayZoomControls(false);
        settings.setAllowFileAccess(true);
        settings.setAllowContentAccess(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setJavaScriptCanOpenWindowsAutomatically(true);
        settings.setSupportMultipleWindows(true);
        settings.setGeolocationEnabled(true);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            settings.setSafeBrowsingEnabled(true);
        }
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(view, true);

        view.addJavascriptInterface(new BayyinahBridge(view), "BayyinahAndroid");
        view.setDownloadListener(new BayyinahDownloadListener());
        view.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest request) {
                return handleUri(v, request.getUrl());
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView v, String url) {
                return handleUri(v, Uri.parse(url));
            }

            @Override
            public void onPageStarted(WebView v, String url, android.graphics.Bitmap favicon) {
                injectPrintAndBlobHooks(v);
            }

            @Override
            public void onPageFinished(WebView v, String url) {
                injectPrintAndBlobHooks(v);
                injectReadyListener(v);
                pollStreamlitReady();
            }
        });
        view.setWebChromeClient(new WebChromeClient() {
            @Override
            public void onGeolocationPermissionsShowPrompt(String origin, GeolocationPermissions.Callback callback) {
                if (hasLocationPermission()) {
                    callback.invoke(origin, true, false);
                } else {
                    pendingGeoCallback = callback;
                    pendingGeoOrigin = origin;
                    requestRuntimePermissions();
                }
            }

            @Override
            public void onPermissionRequest(PermissionRequest request) {
                pendingWebPermission = request;
                if (hasCameraPermission()) {
                    grantWebPermission(request);
                } else {
                    requestRuntimePermissions();
                }
            }

            @Override
            public boolean onShowFileChooser(
                    WebView webView,
                    ValueCallback<Uri[]> filePathCallback,
                    FileChooserParams fileChooserParams
            ) {
                if (MainActivity.this.filePathCallback != null) {
                    MainActivity.this.filePathCallback.onReceiveValue(null);
                }
                MainActivity.this.filePathCallback = filePathCallback;
                Intent content = fileChooserParams.createIntent();
                content.addCategory(Intent.CATEGORY_OPENABLE);
                Intent chooser = Intent.createChooser(content, "اختيار ملف");
                Intent camera = buildCameraIntent();
                if (camera != null) {
                    chooser.putExtra(Intent.EXTRA_INITIAL_INTENTS, new Intent[]{camera});
                }
                try {
                    startActivityForResult(chooser, REQ_FILE);
                } catch (Exception err) {
                    MainActivity.this.filePathCallback = null;
                    filePathCallback.onReceiveValue(null);
                    return false;
                }
                return true;
            }

            @Override
            public boolean onCreateWindow(WebView view, boolean isDialog, boolean isUserGesture, android.os.Message resultMsg) {
                WebView child = createWebView(true);
                popupView = child;
                root.addView(child, matchParent());
                WebView.WebViewTransport transport = (WebView.WebViewTransport) resultMsg.obj;
                transport.setWebView(child);
                resultMsg.sendToTarget();
                return true;
            }

            @Override
            public void onCloseWindow(WebView window) {
                if (window == popupView) {
                    closePopup();
                }
            }
        });
        if (popup) {
            view.setWebViewClient(new WebViewClient() {
                @Override
                public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest request) {
                    return handleUri(v, request.getUrl());
                }

                @Override
                public void onPageStarted(WebView v, String url, android.graphics.Bitmap favicon) {
                    injectPrintAndBlobHooks(v);
                }

                @Override
                public void onPageFinished(WebView v, String url) {
                    injectPrintAndBlobHooks(v);
                    v.evaluateJavascript(
                            "(function(){return !!document.querySelector('.bayyinah-print-bar, .a4-sheet, .report-page');})();",
                            new ValueCallback<String>() {
                                @Override
                                public void onReceiveValue(String value) {
                                    if ("true".equals(value)) {
                                        v.postDelayed(new Runnable() {
                                            @Override
                                            public void run() {
                                                printWebView(v);
                                            }
                                        }, 900);
                                    }
                                }
                            }
                    );
                }
            });
        }
        return view;
    }

    private boolean handleUri(WebView view, Uri uri) {
        if (uri == null) {
            return false;
        }
        String scheme = uri.getScheme() == null ? "" : uri.getScheme();
        if ("blob".equalsIgnoreCase(scheme)) {
            fetchBlobUrl(view, uri.toString(), guessFileName(uri.toString(), null, null));
            return true;
        }
        if ("http".equalsIgnoreCase(scheme) || "https".equalsIgnoreCase(scheme)) {
            return false;
        }
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, uri));
        } catch (Exception ignored) {
        }
        return true;
    }

    private void injectPrintAndBlobHooks(WebView view) {
        String js =
                "(function(){"
                        + "if(window.__bayyinahNativeHooked){return;} window.__bayyinahNativeHooked=true;"
                        + "function notifyPrint(){try{BayyinahAndroid.printPage();}catch(e){}}"
                        + "try{window.print=function(){notifyPrint();};}catch(e){}"
                        + "function hookFrame(win){try{win.print=function(){notifyPrint();};"
                        + "var fs=win.frames; for(var i=0;i<fs.length;i++){hookFrame(fs[i]);}}catch(e){}}"
                        + "hookFrame(window);"
                        + "setInterval(function(){hookFrame(window);},900);"
                        + "function sendBlob(blob,name){var reader=new FileReader();"
                        + "reader.onloadend=function(){var data=String(reader.result||'');"
                        + "var comma=data.indexOf(','); var b64=comma>=0?data.slice(comma+1):data;"
                        + "BayyinahAndroid.saveBase64(b64,name||'download',blob.type||'application/octet-stream');};"
                        + "reader.readAsDataURL(blob);}"
                        + "var origOpen=window.open;"
                        + "window.open=function(url,name,specs){"
                        + "if(url && String(url).indexOf('blob:')===0){"
                        + "fetch(url).then(function(r){return r.blob();}).then(function(b){"
                        + "if((b.type||'').indexOf('text/html')===0){var fr=new FileReader();"
                        + "fr.onload=function(){BayyinahAndroid.openHtml(String(fr.result||''));}; fr.readAsText(b);}"
                        + "else{sendBlob(b,'download');}}).catch(function(){});"
                        + "return {closed:false,close:function(){},focus:function(){},print:function(){notifyPrint();}};"
                        + "}"
                        + "return origOpen?origOpen.call(window,url,name,specs):null;};"
                        + "document.addEventListener('click',function(ev){"
                        + "var a=ev.target; while(a && a.tagName!=='A'){a=a.parentElement;}"
                        + "if(!a) return; var href=a.getAttribute('href')||'';"
                        + "if(href.indexOf('blob:')===0){ev.preventDefault();"
                        + "fetch(href).then(function(r){return r.blob();}).then(function(b){"
                        + "sendBlob(b,a.getAttribute('download')||'download');});}"
                        + "},true);"
                        + "})();";
        view.evaluateJavascript(js, null);
    }

    private void fetchBlobUrl(WebView view, String blobUrl, String fileName) {
        String safeUrl = blobUrl.replace("\\", "\\\\").replace("'", "\\'");
        String safeName = fileName.replace("\\", "\\\\").replace("'", "\\'");
        String js =
                "(function(){fetch('" + safeUrl + "').then(function(r){return r.blob();}).then(function(b){"
                        + "var reader=new FileReader(); reader.onloadend=function(){"
                        + "var data=String(reader.result||''); var comma=data.indexOf(',');"
                        + "var b64=comma>=0?data.slice(comma+1):data;"
                        + "BayyinahAndroid.saveBase64(b64,'" + safeName + "', b.type||'application/octet-stream');};"
                        + "reader.readAsDataURL(b);}).catch(function(){});})();";
        view.evaluateJavascript(js, null);
    }

    private void injectReadyListener(WebView view) {
        String js =
                "(function(){"
                        + "if(window.__bayyinahReadyBound) return; window.__bayyinahReadyBound=true;"
                        + "window.addEventListener('message', function(ev){"
                        + "var d=ev&&ev.data;"
                        + "if(d==='BAYYINAH_READY'||(d&&d.type==='BAYYINAH_READY')){"
                        + "try{BayyinahAndroid.onAppReady();}catch(e){}"
                        + "}"
                        + "});"
                        + "})();";
        view.evaluateJavascript(js, null);
    }

    private void printWebView(final WebView target) {
        if (target == null) {
            return;
        }
        runOnUiThread(new Runnable() {
            @Override
            public void run() {
                try {
                    PrintManager printManager = (PrintManager) getSystemService(PRINT_SERVICE);
                    PrintDocumentAdapter adapter;
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
                        adapter = target.createPrintDocumentAdapter("Bayyinah-A4");
                    } else {
                        adapter = target.createPrintDocumentAdapter();
                    }
                    PrintAttributes attributes = new PrintAttributes.Builder()
                            .setMediaSize(PrintAttributes.MediaSize.ISO_A4)
                            .setColorMode(PrintAttributes.COLOR_MODE_COLOR)
                            .setMinMargins(PrintAttributes.Margins.NO_MARGINS)
                            .build();
                    printManager.print("تقرير بينة", adapter, attributes);
                } catch (Exception err) {
                    Toast.makeText(MainActivity.this, "تعذرت الطباعة", Toast.LENGTH_SHORT).show();
                }
            }
        });
    }

    private void openHtmlPopup(final String html) {
        runOnUiThread(new Runnable() {
            @Override
            public void run() {
                closePopup();
                WebView child = createWebView(true);
                popupView = child;
                root.addView(child, matchParent());
                child.loadDataWithBaseURL(
                        "https://accident-kroky.streamlit.app/",
                        html == null ? "" : html,
                        "text/html",
                        "UTF-8",
                        null
                );
            }
        });
    }

    private void closePopup() {
        if (popupView != null) {
            root.removeView(popupView);
            popupView.destroy();
            popupView = null;
        }
    }

    private Intent buildCameraIntent() {
        if (!hasCameraPermission()) {
            return null;
        }
        try {
            File photo = new File(getCacheDir(), "capture_" + System.currentTimeMillis() + ".jpg");
            cameraImageUri = FileProvider.getUriForFile(this, getPackageName() + ".fileprovider", photo);
            Intent intent = new Intent(MediaStore.ACTION_IMAGE_CAPTURE);
            intent.putExtra(MediaStore.EXTRA_OUTPUT, cameraImageUri);
            intent.addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION | Intent.FLAG_GRANT_READ_URI_PERMISSION);
            return intent;
        } catch (Exception err) {
            cameraImageUri = null;
            return null;
        }
    }

    private void requestRuntimePermissions() {
        List<String> needed = new ArrayList<String>();
        if (!hasLocationPermission()) {
            needed.add(Manifest.permission.ACCESS_FINE_LOCATION);
            needed.add(Manifest.permission.ACCESS_COARSE_LOCATION);
        }
        if (!hasCameraPermission()) {
            needed.add(Manifest.permission.CAMERA);
        }
        if (Build.VERSION.SDK_INT <= 28
                && checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED) {
            needed.add(Manifest.permission.WRITE_EXTERNAL_STORAGE);
        }
        if (!needed.isEmpty()) {
            requestPermissions(needed.toArray(new String[0]), REQ_PERMS);
        }
    }

    private boolean hasLocationPermission() {
        return checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED
                || checkSelfPermission(Manifest.permission.ACCESS_COARSE_LOCATION) == PackageManager.PERMISSION_GRANTED;
    }

    private boolean hasCameraPermission() {
        return checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED;
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode != REQ_PERMS) {
            return;
        }
        if (pendingGeoCallback != null) {
            pendingGeoCallback.invoke(pendingGeoOrigin, hasLocationPermission(), false);
            pendingGeoCallback = null;
            pendingGeoOrigin = null;
        }
        if (pendingWebPermission != null) {
            if (hasCameraPermission()) {
                grantWebPermission(pendingWebPermission);
            } else {
                pendingWebPermission.deny();
            }
            pendingWebPermission = null;
        }
    }

    private void grantWebPermission(PermissionRequest request) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
            request.grant(request.getResources());
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != REQ_FILE || filePathCallback == null) {
            return;
        }
        Uri[] results = null;
        if (resultCode == RESULT_OK) {
            if (data != null && data.getData() != null) {
                results = new Uri[]{data.getData()};
            } else if (cameraImageUri != null) {
                results = new Uri[]{cameraImageUri};
            }
        }
        filePathCallback.onReceiveValue(results);
        filePathCallback = null;
        cameraImageUri = null;
    }

    private String guessFileName(String url, String contentDisposition, String mimeType) {
        String name = URLUtil.guessFileName(url, contentDisposition, mimeType);
        if (name == null || name.trim().isEmpty() || "downloadfile.bin".equals(name)) {
            return "bayyinah-download";
        }
        return name;
    }

    private void enqueueHttpDownload(String url, String userAgent, String contentDisposition, String mimeType) {
        try {
            String fileName = guessFileName(url, contentDisposition, mimeType);
            DownloadManager.Request request = new DownloadManager.Request(Uri.parse(url));
            request.setMimeType(mimeType);
            request.addRequestHeader("User-Agent", userAgent);
            String cookies = CookieManager.getInstance().getCookie(url);
            if (cookies != null) {
                request.addRequestHeader("Cookie", cookies);
            }
            request.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
            request.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, fileName);
            DownloadManager manager = (DownloadManager) getSystemService(DOWNLOAD_SERVICE);
            manager.enqueue(request);
            Toast.makeText(this, "بدأ التنزيل إلى مجلد التنزيلات", Toast.LENGTH_SHORT).show();
        } catch (Exception err) {
            Toast.makeText(this, "تعذر تنزيل الملف", Toast.LENGTH_SHORT).show();
        }
    }

    private void saveBytesToDownloads(byte[] data, String fileName, String mimeType) {
        String safeName = (fileName == null || fileName.trim().isEmpty()) ? "bayyinah-download" : fileName.trim();
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                ContentValues values = new ContentValues();
                values.put(MediaStore.Downloads.DISPLAY_NAME, safeName);
                values.put(MediaStore.Downloads.MIME_TYPE, mimeType == null ? "application/octet-stream" : mimeType);
                values.put(MediaStore.Downloads.IS_PENDING, 1);
                Uri uri = getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values);
                if (uri == null) {
                    throw new IllegalStateException("MediaStore insert failed");
                }
                OutputStream out = getContentResolver().openOutputStream(uri);
                if (out == null) {
                    throw new IllegalStateException("MediaStore stream failed");
                }
                out.write(data);
                out.close();
                values.clear();
                values.put(MediaStore.Downloads.IS_PENDING, 0);
                getContentResolver().update(uri, values, null, null);
            } else {
                File dir = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS);
                if (!dir.exists()) {
                    dir.mkdirs();
                }
                File outFile = new File(dir, safeName);
                FileOutputStream fos = new FileOutputStream(outFile);
                fos.write(data);
                fos.close();
            }
            Toast.makeText(this, "حُفظ الملف في التنزيلات", Toast.LENGTH_SHORT).show();
        } catch (Exception err) {
            try {
                File fallback = new File(getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS), safeName);
                FileOutputStream fos = new FileOutputStream(fallback);
                fos.write(data);
                fos.close();
                Toast.makeText(this, "حُفظ الملف في مجلد التطبيق", Toast.LENGTH_SHORT).show();
            } catch (Exception ignored) {
                Toast.makeText(this, "تعذر حفظ الملف", Toast.LENGTH_SHORT).show();
            }
        }
    }

    private class BayyinahDownloadListener implements DownloadListener {
        @Override
        public void onDownloadStart(String url, String userAgent, String contentDisposition, String mimeType, long contentLength) {
            if (url != null && url.startsWith("blob:")) {
                WebView target = popupView != null ? popupView : webView;
                fetchBlobUrl(target, url, guessFileName(url, contentDisposition, mimeType));
                return;
            }
            enqueueHttpDownload(url, userAgent, contentDisposition, mimeType);
        }
    }

    private class BayyinahBridge {
        private final WebView owner;

        BayyinahBridge(WebView owner) {
            this.owner = owner;
        }

        @JavascriptInterface
        public void printPage() {
            printWebView(popupView != null ? popupView : owner);
        }

        @JavascriptInterface
        public void onAppReady() {
            runOnUiThread(new Runnable() {
                @Override
                public void run() {
                    pollStreamlitReady();
                }
            });
        }

        @JavascriptInterface
        public void openHtml(String html) {
            openHtmlPopup(html);
        }

        @JavascriptInterface
        public void saveBase64(String base64, String fileName, String mimeType) {
            try {
                byte[] data = Base64.decode(base64 == null ? "" : base64, Base64.DEFAULT);
                saveBytesToDownloads(data, fileName, mimeType);
            } catch (Exception err) {
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        Toast.makeText(MainActivity.this, "تعذر حفظ الملف", Toast.LENGTH_SHORT).show();
                    }
                });
            }
        }
    }
}
