"""Offline live-login state, cancellation and protocol isolation tests."""
import sys, threading, json
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from feichuan_downloader.douyin_login import DouyinLoginChecker
from feichuan_downloader.worker import WorkerService
from feichuan_downloader.protocol import decode_request, encode_message, ProtocolError
class Client:
    closed=False
    def __init__(self, states): self.states=iter(states); self.opened=0
    def command(self, method, params, **kw):
        if '__FEICHUAN_DOUYIN_OPEN_LOGIN__' in params['expression']:
            self.opened+=1; return {'result':{'value':True}}
        return {'result':{'value':next(self.states,'unknown')}}
class Provider:
    def __init__(self, states): self.client=Client(states); self.opens=0; self.closed=False
    def open(self,*a,**kw): self.opens+=1; return self
    def __enter__(self): return self
    def __exit__(self,*a): self.closed=True

def run():
    q,l=Provider(['logged_in']),Provider([])
    c=DouyinLoginChecker(quiet_provider=q,login_provider=l)
    assert c.check()['logged_in'] and q.closed and l.opens==0
    q,l=Provider(['logged_out']),Provider(['logged_out','logged_in'])
    c=DouyinLoginChecker(quiet_provider=q,login_provider=l)
    c._wait=lambda *_:None
    assert c.check()['logged_in'] and q.closed and l.closed and l.client.opened==1
    q,l=Provider(['unknown']),Provider([])
    c=DouyinLoginChecker(quiet_provider=q,login_provider=l,check_timeout=.001)
    c._wait=lambda *_:None
    try: c.check()
    except RuntimeError as e: assert '网络' in str(e)
    else: raise AssertionError('Network error claimed login')
    assert l.opens==0 and q.closed
    q,l=Provider(['logged_out']),Provider(['logged_out'])
    c=DouyinLoginChecker(quiet_provider=q,login_provider=l)
    cancelled=threading.Event()
    def cancel_wait(*_): cancelled.set(); c._cancel(cancelled)
    c._wait=cancel_wait
    try: c.check(cancel_event=cancelled)
    except RuntimeError as e: assert '取消' in str(e)
    else: raise AssertionError('Cancellation ignored')
    assert l.closed
    q,l=Provider(['logged_out']),Provider([]);l.client.closed=True
    c=DouyinLoginChecker(quiet_provider=q,login_provider=l)
    try: c.check()
    except RuntimeError as e: assert '窗口已关闭' in str(e)
    else: raise AssertionError('Closed browser claimed login')
    q,l=Provider(['logged_out']),Provider([])
    c=DouyinLoginChecker(quiet_provider=q,login_provider=l,login_timeout=0)
    try: c.check()
    except RuntimeError as e: assert '超时' in str(e)
    else: raise AssertionError('Timeout claimed login')
    messages=[]; service=WorkerService(emit=messages.append)
    with patch('feichuan_downloader.douyin_login.DouyinLoginChecker') as factory:
        factory.return_value.check.return_value={'logged_in':True,'message':'抖音已登录。'}
        service.dispatch(decode_request(encode_message('login','douyin_login.check',{})))
        thread=service._task_thread
        if thread: thread.join(3)
    result=json.loads(messages[-1]); assert result['type']=='douyin_login.check.result'
    assert result['payload']['logged_in']; assert not service._background_busy()
    assert not service.coordinator.busy
    started=threading.Event()
    def wait_for_cancel(**kwargs):
        started.set()
        assert kwargs['cancel_event'].wait(3)
        raise RuntimeError('抖音登录检查已取消。')
    with patch('feichuan_downloader.douyin_login.DouyinLoginChecker') as factory:
        factory.return_value.check.side_effect=wait_for_cancel
        service.dispatch(decode_request(encode_message('waiting','douyin_login.check',{})))
        assert started.wait(1)
        try: service.dispatch(decode_request(encode_message('duplicate','douyin_login.check',{})))
        except ProtocolError as e: assert e.code=='worker_busy'
        else: raise AssertionError('Concurrent profile operation accepted')
        thread=service._task_thread
        service.handle(decode_request(encode_message('cancel','cancel',{})))
        if thread: thread.join(3)
        assert not service._background_busy()
        factory.return_value.check.side_effect=None
        factory.return_value.check.return_value={'logged_in':True,'message':'抖音已登录。'}
        service.dispatch(decode_request(encode_message('retry','douyin_login.check',{})))
        thread=service._task_thread
        if thread: thread.join(3)
        assert not service._login_check_cancel.is_set()
        assert json.loads(messages[-1])['payload']['logged_in']
    print('douyin login smoke passed')
if __name__=='__main__':run()
