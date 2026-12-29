@echo off
chcp 65001 >nul
setlocal

:: ===================================================================
:: Chiken HTTPS初期設定スクリプト（研究室メンバー向け, Issue #26）
::
:: 以下の2つを1回の実行でまとめて行う。
::   1. hostsファイルへ knowledge.lab.local / auth.lab.local / portal.lab.local
::      を設定（名前解決。既存の同名エントリは置き換える）
::   2. Chikenのルート証明書(chiken-root-ca.crt)をこのPCへ信頼登録
::
:: 使い方:
::   - http://サーバのLAN内IP/ からダウンロードする（Issue #105）。下の HOST_IP は、
::     ダウンロード時にサーバ（Caddy）がアクセス先のIPへ書き換える。
::     ファイルを直接配る場合は、HOST_IP を手で書き換えること
::     （リポジトリ内のこのファイルでは初期値のままにする。Caddyfileが置換の目印に使うため）
::   - 実行時は「管理者として実行」を選ぶこと（hosts書き込み・証明書登録に必要）
::   - 同じフォルダに chiken-root-ca.crt があればそれを使い、無ければサーバから取得する
:: ===================================================================

set HOST_IP=192.0.2.1
set "CERT_FILE=%~dp0chiken-root-ca.crt"
set "CERT_TMP=%TEMP%\chiken-root-ca.crt"
set HOSTS_FILE=%WINDIR%\System32\drivers\etc\hosts

if "%HOST_IP%"=="192.0.2.1" (
    echo [エラー] HOST_IP が初期値のままです。サーバの配布ページ http://サーバのIPアドレス/ からダウンロードし直してください。
    pause
    exit /b 1
)

net session >nul 2>&1
if %errorlevel% neq 0 (
    echo [エラー] 管理者として実行してください（このファイルを右クリック→「管理者として実行」）。
    pause
    exit /b 1
)

if not exist "%CERT_FILE%" (
    echo 証明書をサーバから取得します: http://%HOST_IP%/chiken-root-ca.crt
    "%SystemRoot%\System32\curl.exe" -fsS --noproxy "*" --connect-timeout 10 --max-time 30 -o "%CERT_TMP%" "http://%HOST_IP%/chiken-root-ca.crt"
    if errorlevel 1 (
        echo [エラー] 証明書を取得できませんでした。研究室のLANにつながっているか確認してください。
        pause
        exit /b 1
    )
    set "CERT_FILE=%CERT_TMP%"
)

echo.
echo === 1/2: hostsファイルへ名前解決を設定します ===
:: 既存の同名エントリ（127.0.0.1向けや旧IP向け）が残っていると正しく接続できないため、
:: 該当行を削除してから追記し直す。元のhostsは hosts.chiken.bak として退避する。
:: search.lab.local は portal.lab.local/search/ へ移行済み（Issue #90）のため、追記はせず削除のみ行う。
set HOSTS_TMP=%TEMP%\hosts.chiken.tmp
copy /y "%HOSTS_FILE%" "%HOSTS_FILE%.chiken.bak" >nul
findstr /v /l /i /c:"knowledge.lab.local" /c:"auth.lab.local" /c:"search.lab.local" /c:"portal.lab.local" "%HOSTS_FILE%" > "%HOSTS_TMP%"
copy /y "%HOSTS_TMP%" "%HOSTS_FILE%" >nul
if errorlevel 1 (
    echo [エラー] hostsファイルの書き換えに失敗しました。
    pause
    exit /b 1
)
del "%HOSTS_TMP%" >nul 2>&1

:: 末尾が改行で終わっていない場合に行が連結されないよう、先に空行を入れる
echo.>> "%HOSTS_FILE%"
for %%H in (knowledge.lab.local auth.lab.local portal.lab.local) do (
    echo %HOST_IP%  %%H>> "%HOSTS_FILE%"
    echo 設定しました: %HOST_IP%  %%H
)
ipconfig /flushdns >nul

echo.
echo === 2/2: ルートCA証明書を信頼ストアへ登録します ===
certutil -addstore -f "ROOT" "%CERT_FILE%"
if %errorlevel% neq 0 (
    echo [エラー] 証明書の登録に失敗しました。
    pause
    exit /b 1
)
if "%CERT_FILE%"=="%CERT_TMP%" del "%CERT_TMP%" >nul 2>&1

echo.
echo === 完了しました ===
echo ブラウザで https://portal.lab.local を開いて動作確認してください。
pause
