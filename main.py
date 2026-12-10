"""Shared WebLink gateway. Production delivery is disabled unless explicitly enabled."""
import datetime
import hmac
import logging
import os
import threading
import simplejson
import requests
import tornado.httpserver
import tornado.ioloop
import tornado.netutil
import tornado.options
import tornado.process
import tornado.web
from tornado.options import define, options
from bson.objectid import ObjectId
from runtime_config import required, delivery_enabled, validate_configuration, new_database, new_apns_client
from pymongo.errors import PyMongoError
from apns_client import APNsError
from merchant_targets import ToolError, normalized_tokens, valid_loginid, merchant_fingerprint

class BaseHandler(tornado.web.RequestHandler):

    def sendKaradenPush(self, mobile, message_text):
        logging.info('sendKaradenPushを実行します')
        obj = {'Token': required('KARADEN_PUSH_ACCESS_KEY'), 'To': mobile, 'DocomoMessage': message_text, 'SoftbankMessage': message_text, 'RakutenMessage': message_text, 'AuMessage': message_text, 'OptionMessage': message_text, 'SecurityCode': required('KARADEN_SECURITY_CODE')}
        try:
            r = requests.post(required('KARADEN_API_URL'), data=obj, timeout=(5.0, 7.5))
            received_json = simplejson.loads(r.content)
            karaden_status = self.get_json(received_json, 'status')
            karaden_message_id = self.get_json(received_json, 'messageId')
        except (requests.RequestException, ValueError, TypeError, AttributeError):
            logging.error('SMS provider request failed')
            raise RuntimeError('SMS provider request failed') from None
        return (karaden_status, karaden_message_id)

    def isDebugUser(self, tel):
        is_debug_user = False
        try:
            d_DB = self.debug_member_collection.find_one({'tel': tel, 'available_flg': 1})
            if d_DB:
                is_debug_user = True
            if is_debug_user == True:
                pass
        except:
            pass
        return is_debug_user

    def orderActionDataStore(self, status, record_id, increment_num, furikae_flg, _state_flg):
        logging.info(u'Dash端末からの配車依頼を受けてorderActionDataStoreを実行中!!!!!!!')
        if increment_num == '':
            return
        a_DB = {'order_number': increment_num, 'order_status': status}
        if self.order_action_collection.count_documents(a_DB) == 0:
            result_record_id = self.order_action_collection.insert_one({'record_date': datetime.datetime.now(), 'order_number': increment_num, 'order_status': status, 'link_flg': 0, 'record_id': record_id, 'furikae_flg': furikae_flg, '_state_flg': _state_flg}).inserted_id
        else:
            logging.info(u'すでに同じデータが保存されているためorderActionDataStoreの保存処理を中断しました。')

    def get_json(self, body, target_key):
        result = ''
        try:
            result = body[target_key]
        except KeyError:
            result = ''
        return result

    def convertGoodToken(self, apple_notif_token):
        apple_notif_token = apple_notif_token.replace('&lt;', '')
        apple_notif_token = apple_notif_token.replace('<', '')
        apple_notif_token = apple_notif_token.replace('&gt;', '')
        apple_notif_token = apple_notif_token.replace('>', '')
        apple_notif_token = apple_notif_token.replace(' ', '')
        return apple_notif_token

    def asyncPushToiPad(self, token, record_id, sound_setting, status, message_text=None):
        if token != '':
            thread = threading.Thread(target=self.pushMsgToiPad2, args=(token, record_id, sound_setting, status, message_text))
            thread.start()

    def getValueWithKey(self, obj, keyname, default_value):
        result = default_value
        try:
            result = obj[keyname]
        except KeyError:
            pass
        if result == None:
            result = ''
        return result

    def pushMsgToiPad2(self, token, record_id, sound_setting, status_code, message_text=None):
        logging.info('-----------------------##################### HTTP/2でOAへプッシュ開始 #####################')
        pushstatus = ''
        if token == '':
            pushstatus = 'ng'
        else:
            try:
                soundtype = 'type11.aif'
                if sound_setting == '2':
                    soundtype = 'type12.aif'
                if sound_setting == '3':
                    soundtype = 'type13.aif'
                sendmessage = ''
                if status_code == '00':
                    sendmessage = '配車依頼を受付しました'
                if status_code == '09':
                    sendmessage = '自動キャンセルされました'
                if status_code == '19':
                    sendmessage = '自動キャンセルされました'
                if status_code == '30':
                    sendmessage = '配車引受完了しました'
                if status_code == '39':
                    sendmessage = 'お客様によるキャンセル'
                if status_code == '101010101010':
                    sendmessage = 'HTTP/2によるプッシュ送信テスト'
                if message_text is not None:
                    sendmessage = message_text
                client = new_apns_client('OA', False)
                token = self.convertGoodToken(token)
                try:
                    logging.info(u'use_sandbox=Falseで送信します')
                    response_1 = client.send_message(token, sendmessage, content_available=False, sound=soundtype, action_loc_key='msg', badge=1, loc_args=[status_code, record_id])
                    try:
                        pass
                    except:
                        logging.error('Notification operation failed')
                    pushstatus = 'ok'
                except APNsError as error:
                    if error.reason not in {'BadDeviceToken', 'DeviceTokenNotForTopic'}:
                        raise
                    logging.info('use_sandbox=Trueで再送信します')
                    client_dev = new_apns_client('OA', True)
                    try:
                        response_2 = client_dev.send_message(token, sendmessage, content_available=False, sound=soundtype, action_loc_key='msg', badge=1, loc_args=[status_code, record_id])
                        try:
                            pass
                        except:
                            logging.error('Notification operation failed')
                        pushstatus = 'ok'
                    except:
                        pushstatus = 'ng'
                pushstatus = 'ok'
            except:
                logging.error('Notification operation failed')
                pushstatus = 'ng'
        return pushstatus

class OutBoundHandler(BaseHandler):

    def get(self):
        self.write("I don't have get scheme.")

    def post(self):
        return_result = ''
        return_response = ''
        return_class = ''
        return_mode = ''
        return_process_date = ''
        return_distribution_list = ''
        return_resulterr = ''
        return_responseerr = ''
        try:
            json = simplejson.loads(self.request.body)
            if not isinstance(json, dict):
                raise ValueError('Request must be an object')
            if any((not isinstance(json.get(key, ''), str) for key in ['id', 'password', 'class', 'mode', 'title', 'body', 'order_id', 'orderstatus_flg', 'merchant_loginid', 'recipient_fingerprint'])):
                raise ValueError('Invalid field type')
            targets = json.get('distribution_list', [])
            if not isinstance(targets, list):
                raise ValueError('Invalid distribution list')
            if json.get('class') == 'K' and any((not isinstance(x, dict) or not isinstance(x.get('number'), str) for x in targets)):
                raise ValueError('Invalid SMS target')
            if json.get('class') in {'A', 'F'}:
                if json.get('title') == 'TO_OA_MESSAGE_SILENT':
                    if any((not isinstance(x, str) for x in targets)):
                        raise ValueError('Invalid silent push target')
                elif json.get('title') != 'TO_OA_MESSAGE':
                    if any((not isinstance(x, dict) or not isinstance(x.get('token_id'), str) or (json.get('class') == 'A' and json.get('mode') == '1' and (not isinstance(x.get('personal_id'), str) or not ObjectId.is_valid(x['personal_id']))) for x in targets)):
                        raise ValueError('Invalid push target')
        except (ValueError, TypeError):
            self.set_status(400)
            self.write({'result': 'fail', 'response': 'invalid_request'})
            return
        server_id = self.getValueWithKey(json, 'id', '')
        server_pw = self.getValueWithKey(json, 'password', '')
        msg_class = self.getValueWithKey(json, 'class', '')
        mode = self.getValueWithKey(json, 'mode', '')
        title = self.getValueWithKey(json, 'title', '')
        body = self.getValueWithKey(json, 'body', '')
        order_id = self.getValueWithKey(json, 'order_id', '')
        orderstatus_flg = self.getValueWithKey(json, 'orderstatus_flg', '')
        distribution_list = self.getValueWithKey(json, 'distribution_list', [])
        merchant_loginid = self.getValueWithKey(json, 'merchant_loginid', '')
        recipient_fingerprint = self.getValueWithKey(json, 'recipient_fingerprint', '')
        notification_target_count = None
        return_class = msg_class
        return_mode = mode
        karaden_status, karaden_message_id = ('', '')
        if not hmac.compare_digest(server_id.encode('utf-8'), required('WEBLINK_INBOUND_ID').encode('utf-8')) or not hmac.compare_digest(server_pw.encode('utf-8'), required('WEBLINK_INBOUND_PASSWORD').encode('utf-8')):
            return_result = 'fail'
            return_response = 'fail'
        else:
            if not delivery_enabled():
                self.set_status(503)
                self.write({'result': 'fail', 'response': 'delivery_disabled', 'return_class': msg_class, 'mode': mode, 'process_date': datetime.datetime.now().strftime('%Y/%m/%d %H:%M:%S'), 'karaden_status': '', 'karaden_message_id': ''})
                return
            logging.info(u'認証OK')
            return_result = 'ok'
            if return_class == 'A' or return_class == 'F' or return_class == 'K':
                logging.info(u'クラス種類チェックOK')
                if return_mode == '1' or return_mode == '2':
                    logging.info(u'mode種類チェックOK')
                    if return_mode == '1':
                        if not ObjectId.is_valid(order_id):
                            logging.info(u'1003 - mode=1にも関わらずオーダーIDが未設定のためエラー')
                            return_response = '1003'
                        else:
                            logging.info(u'オーダーIDの値OK')
                            order_DB = self.order_collection.find_one({'_id': ObjectId(order_id)})
                            if not order_DB:
                                logging.info(u'1006 - オーダーIDに該当する配車レコードがないためエラー')
                                return_response = '1006'
                            elif orderstatus_flg == '':
                                logging.info(u'1004 - mode=1でかつオーダーIDがあるにもにも関わらずオーダーステータスフラグが未設定のためエラー')
                                return_response = '1004'
                    if return_response == '':
                        if body == '':
                            logging.info(u'1002 - 送信メッセージが未設定のためエラー')
                            return_response = '1002'
                        elif len(distribution_list) == 0 and not (return_class == 'A' and mode == '2' and title == 'TO_OA_MESSAGE' and merchant_loginid):
                            logging.info(u'1005 - 配列リストが未設定のためエラー')
                            return_response = '1005'
                    if return_response == '':
                        logging.info(u'値チェック完了！送信処理を行います')
                        if return_class == 'A':
                            if title == 'TO_OA_MESSAGE':
                                logging.info(u'OAへのAPNsプッシュ送信を行います')
                                if mode == '2' and merchant_loginid:
                                    try:
                                        notification_target_count = self.sendAPNsMessageToMerchant(merchant_loginid, body, recipient_fingerprint)
                                    except ToolError as error:
                                        self.set_status(409 if str(error) in {'merchant_targets_changed_preview_again', 'merchant_loginid_not_unique'} else 400)
                                        self.write({'result': 'fail', 'response': str(error), 'return_class': msg_class, 'mode': mode})
                                        return
                                    except PyMongoError:
                                        self.set_status(503)
                                        self.write({'result': 'fail', 'response': 'merchant_lookup_failed', 'return_class': msg_class, 'mode': mode})
                                        return
                                else:
                                    self.sendAPNsMessageForOA(order_id, orderstatus_flg)
                            elif title == 'TO_OA_MESSAGE_SILENT':
                                logging.info(u'OAへのサイレントAPNsプッシュ送信を行います')
                                thread = threading.Thread(target=self.executeSilentPushToiPad, args=(distribution_list, 'default'))
                                thread.start()
                            else:
                                logging.info(u'APNsへのプッシュ送信を行います')
                                self.sendAPNsMessage(mode, title, body, order_id, orderstatus_flg, distribution_list)
                        elif return_class == 'F':
                            logging.info(u'Firebaseへのプッシュ送信を行います')
                            self.sendFireBaseMessage(mode, title, body, order_id, orderstatus_flg, distribution_list)
                        elif return_class == 'K':
                            karaden_status, karaden_message_id = self.sendKaradenPush(distribution_list[0]['number'], body)
                        return_response = 'ok'
                else:
                    logging.info(u'1001 - mode未設定または1・2以外の値が入っているエラー')
                    return_response = '1001'
            else:
                logging.info(u'1000 - クラス未設定またはA/F/K以外の値が入っているエラー')
                return_response = '1000'
        return_process_date = datetime.datetime.now().strftime('%Y/%m/%d %H:%M:%S')
        alldata = {'result': return_result, 'response': return_response, 'return_class': return_class, 'mode': return_mode, 'process_date': return_process_date, 'karaden_status': karaden_status, 'karaden_message_id': karaden_message_id}
        if notification_target_count is not None:
            alldata['notification_target_count'] = notification_target_count
        postdata = simplejson.dumps(alldata)
        self.set_header('Content-Type', 'application/json; charset=UTF-8')
        return self.write(postdata)

    def sendAPNsMessage(self, mode, title, body, order_id, orderstatus_flg, distribution_list):
        for targetobj in distribution_list:
            if mode == '1':
                user_DB = self.user_collection.find_one({'_id': ObjectId(targetobj['personal_id'])})
                if user_DB:
                    soundtype = self.getValueWithKey(user_DB, 'sound_filename', 'default')
                    thread = threading.Thread(target=self.executePush2, args=(targetobj['token_id'], body, orderstatus_flg, order_id, soundtype))
                    thread.start()
            else:
                thread = threading.Thread(target=self.executePush2, args=(targetobj['token_id'], body, '9999', '', 'default'))
                thread.start()

    def sendAPNsMessageForOA(self, order_id, orderstatus_flg):
        order_DB = self.order_collection.find_one({'_id': ObjectId(order_id)})
        if order_DB:
            m_DB = self.merchant_collection.find_one({'_id': ObjectId(order_DB['target_record_id'])})
            real_order_record_id = order_id
            if m_DB:
                logging.info('加盟店に対してPUSHで通知する')
                target_apple_notif_tokens = self.getValueWithKey(m_DB, 'apple_notif_token_array', [])
                sound_setting = self.getValueWithKey(m_DB, 'sound_setting', '1')
                for m in target_apple_notif_tokens:
                    self.asyncPushToiPad(m, real_order_record_id, sound_setting, orderstatus_flg)

    def sendAPNsMessageToMerchant(self, loginid, message_text, expected_fingerprint=''):
        """Mode 2 OA notification by merchant loginid, using the regular OA dispatcher."""
        loginid = valid_loginid(loginid)
        cursor = self.merchant_collection.find(
            {'loginid': loginid}, {'_id': 0, 'apple_notif_token_array': 1, 'sound_setting': 1},
            max_time_ms=3000,
        ).limit(2)
        try:
            records = list(cursor)
        finally:
            cursor.close()
        if not records:
            raise ToolError('merchant_not_found')
        if len(records) != 1:
            raise ToolError('merchant_loginid_not_unique')
        record = records[0]
        tokens = normalized_tokens(record.get('apple_notif_token_array'), 1000)
        sound = record.get('sound_setting', '1')
        fingerprint = merchant_fingerprint(tokens, sound)
        if expected_fingerprint and not hmac.compare_digest(expected_fingerprint.encode('utf-8'), fingerprint.encode('ascii')):
            raise ToolError('merchant_targets_changed_preview_again')
        # The existing 101010101010 OA code is for a visible notification test.
        # No order record is created or changed; both OA routes use the same sender.
        for token in tokens:
            self.asyncPushToiPad(token, '', sound, '101010101010', message_text)
        return len(tokens)

    def sendFireBaseMessage(self, mode, title, body, order_id, orderstatus_flg, distribution_list):
        FIREBASE_SERVER_KEY = required('FIREBASE_SERVER_KEY')
        fcm_api = required('FIREBASE_LEGACY_API_URL')
        for targetobj in distribution_list:
            token = targetobj['token_id']
            status_code = orderstatus_flg
            textvalue = body
            target_record_id = order_id
            try:
                data = {'registration_ids': [token], 'data': {'push_msg': textvalue, 'push_code': status_code, 'order_record_id': target_record_id}}
                headers = {'Authorization': 'key=' + FIREBASE_SERVER_KEY, 'Content-type': 'application/json'}
                r = requests.post(fcm_api, headers=headers, json=data, timeout=(5.0, 7.5))
            except:
                pass

    def executeSilentPushToiPad(self, tokens, exectype):
        pushstatus = ''
        for token in tokens:
            token = token.replace(' ', '').replace('<', '').replace('>', '')
            try:
                client = new_apns_client('OA', False)
                try:
                    logging.info(u'use_sandbox=Falseで送信します')
                    client.send_message(token, None, content_available=True, badge=0)
                    logging.info(u'HTTP/2 PROD ====> OK')
                    pushstatus = 'ok'
                except APNsError as error:
                    if error.reason not in {'BadDeviceToken', 'DeviceTokenNotForTopic'}:
                        raise
                    logging.info('use_sandbox=Trueで再送信します')
                    client_dev = new_apns_client('OA', True)
                    try:
                        client_dev.send_message(token, None, content_available=True, badge=0)
                        pushstatus = 'ok'
                        logging.info(u'HTTP/2 DEV ====> OK')
                    except:
                        logging.error('Notification operation failed')
                        pushstatus = 'ng'
            except:
                pushstatus = 'ng'

    def executePush2(self, token, textvalue, status_code, target_record_id, soundtype):
        logging.info('-----------------------##################### HTTP/2でスマホユーザへプッシュ開始 #####################')
        pushstatus = ''
        try:
            client = new_apns_client('APP', False)
            token = self.convertGoodToken(token)
            loc_key = ''
            if status_code != '9999':
                loc_key = textvalue
            try:
                client.send_message(token, textvalue, content_available=False, sound=soundtype, action_loc_key='PUSH', loc_key=loc_key, badge=1, loc_args=[status_code, textvalue, target_record_id])
                pushstatus = 'ok'
            except APNsError as error:
                if error.reason not in {'BadDeviceToken', 'DeviceTokenNotForTopic'}:
                    raise
                client_dev = new_apns_client('APP', True)
                try:
                    client_dev.send_message(token, textvalue, content_available=False, sound=soundtype, action_loc_key='PUSH', loc_key=loc_key, badge=1, loc_args=[status_code, textvalue, target_record_id])
                    pushstatus = 'ok'
                except:
                    pushstatus = 'ng'
        except:
            pass

class Application(tornado.web.Application):

    def __init__(self, database=None):
        configure_database(database)
        handlers = [('/out_bound', OutBoundHandler)]
        settings = {'static_path': os.path.join(os.path.dirname(__file__), 'static'), 'debug': False}
        tornado.web.Application.__init__(self, handlers, **settings)

def configure_database(database=None):
    if database is None:
        connection, database = new_database()
    else:
        connection = None
    BaseHandler._connection = connection
    BaseHandler._database = database
    BaseHandler.admin_user_collection = database.UserData
    BaseHandler.user_collection = database.PersonData
    BaseHandler.order_collection = database.OrderData
    BaseHandler.order_temp_collection = database.OrderTempData
    BaseHandler.order_action_collection = database.OrderActionData
    BaseHandler.order_action_data_collection = database.OrderActionData
    BaseHandler.merchant_collection = database.MerchantBaseData
    BaseHandler.reject_setting_collection = database.RejectSettingsData
    BaseHandler.dash_global_setting_collection = database.DashGlobalSettingData
    BaseHandler.dash_device_collection = database.DashDeviceData
    BaseHandler.push_message_collection = database.PushMessageData
    BaseHandler.push_msg_collection = database.PushMessageData
    BaseHandler.test_push_message_collection = database.TestPushMessageData
    BaseHandler.okimari_collection = database.OkimariHaisyaData
    BaseHandler.master_order_increment_collection = database.OrderMasterIncrementData
    BaseHandler.app_uid_collection = database.AppUID
    BaseHandler.one_dial_web_login_collection = database.OneDialWebLoginData
    BaseHandler.line_follow_log_collection = database.LineFollowLogData
    BaseHandler.line_app_collection = database.LineAppData
    BaseHandler.line_connect_collection = database.LineConnectData
    BaseHandler.line_order_reject_taxi_list_collection = database.LineOrderRejectTaxiListData
    BaseHandler.arrive_notif_log_collection = database.ArrivalNotificationData
    BaseHandler.history_collection = database.HistoryData
    BaseHandler.total_point_collection = database.TotalPoint
    BaseHandler.temp_point_collection = database.TempPointData
    BaseHandler.point_history_collection = database.PointHistoryData
    BaseHandler.line_cancel_collection = database.LineOrderCancelData
    BaseHandler.personal_id_relational_collection = database.PersonalIdRelationalData
    BaseHandler.kari_point_collection = database.KariPointData
    BaseHandler.ruikei_point_collection = database.RuikeiPointData
    BaseHandler.service_link_collection = database.ServiceLinkData
    BaseHandler.netpayment_order_collection = database.NetPaymentOrderData
    BaseHandler.linked_shared_richmenu_collection = database.LinkedSharedRichMenuLogData
    BaseHandler.line_webhook_log_collection = database.LineWebhookLogData
    BaseHandler.debug_member_collection = database.DebugMemberCollection
    BaseHandler.line_merchant_list_request_colletion = database.LineMerchantListRequestData
define('port', default=59100, help='local gateway port', type=int)
define('address', default='127.0.0.1', help='bind address', type=str)
define('workers', default=6, help='worker process count', type=int)

def main():
    tornado.options.parse_command_line()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    for name in ['httpx', 'httpcore', 'hpack', 'h2', 'pymongo']:
        logging.getLogger(name).setLevel(logging.WARNING)
    validate_configuration()
    sockets = tornado.netutil.bind_sockets(options.port, address=options.address)
    if options.workers != 1:
        tornado.process.fork_processes(options.workers)
    server = tornado.httpserver.HTTPServer(Application(), max_body_size=1024 * 1024)
    server.add_sockets(sockets)
    tornado.ioloop.IOLoop.current().start()
if __name__ == '__main__':
    main()
