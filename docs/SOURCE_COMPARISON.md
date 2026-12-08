# 旧WebLink2台の比較

確認日: 2026-12-08 JST

## アプリと認証情報

`/var/www/html/WebLinkApp/` の実行コード・ログ設定・静的ファイルに差分はありません。
WebLink1のコピーを統合元とし、WebLink2とのSHA-256一致を確認しました。
APNs秘密鍵も2台で一致しています。実際の鍵と旧コード原本はリポジトリ外に保全しています。

| ファイル | SHA-256（2台共通） |
|---|---|
| main.py | 9a057fa3ef0df94485c93dc86cb54ddf9f9db3b08b1109a480e474f01fef7805 |
| logging.json | c81b5ab18f455b28b20c2da00cc2b772086173998861d7bd481cbe1bc1d2ad75 |
| static/loading.gif | 1c6e7a0282014b1aa855f8accc0fdb4929b16b86f745049974b48ab2a2b03eb7 |

## 実行環境の差分

コードは同一ですが、Pythonの配置場所と一部の導入ライブラリに差があります。

| 項目 | WebLink1 | WebLink2 |
|---|---|---|
| 稼働Python | /root/.pyenv/versions/3.9.16/bin/python | /home/mcsuser/.pyenv/versions/3.9.16/bin/python |
| Python版 | 3.9.16 | 3.9.16 |
| aioapns | 2.2 | 未導入 |
| charset-normalizer | 2.1.1 | 3.0.1 |
| urllib3 | 1.26.13 | 1.26.14 |

両台ともrootで実行され、rootの `@reboot python .../main.py` で起動されていました。
Tornado 6.2・PyMongo 4.3.3・gobiko.apns 0.1.6などの使用ライブラリは共通です。
aioapnsは旧コードでimportされていません。

新環境ではどちらかの古いvenvを複製せず、専用ユーザー・専用venv・共通lockへ統一しています。
元サーバーのコード・cron・プロセスは変更していません。

## 互換性の確認

weblink11のPython 3.12環境で23件の試験に成功しました。認証・業務エラー・SMS・
APNs・サイレントAPNs・旧FCMの分岐、PyMongo 4用API、ログへの機密出力防止、
APNsのES256署名・HTTP/2設定・タイムアウト時の再送防止を含みます。

さらに旧コードと新コードのハンドラーを通信なしで比較し、認証失敗、入力エラー、
SMS、APNs、OA、サイレント通知、FCMの14ケースで応答の一致を確認しました。
日時だけは比較から除外しています。通知先のプロバイダーはすべてモックです。

実プロバイダー・実端末での動作確認の代わりにはなりません。
