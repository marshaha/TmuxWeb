import json, subprocess, base64, time, sys
def call(name, args):
    open('/tmp/args.json','w').write(json.dumps(args))
    r=subprocess.run(['python3','/home/hatch/workspace/custom-connectors/custom.mcphub-robo/bin/client.py','call-tool','--name',name,'--arguments-file','/tmp/args.json'],capture_output=True,text=True,timeout=90)
    return r.stdout
def shot(path):
    d=json.loads(call('carryseed_screen',{"image":True,"text":True}))
    for c in d['content']:
        if c['type']=='image': open(path,'wb').write(base64.b64decode(c['data']))
        if c['type']=='text':
            t=json.loads(c['text']); print(t.get('app')); print([(x['text'],x['x'],x['y']) for x in t['texts']][:45])
    return t
if __name__=='__main__':
    print(call('carryseed_open',{"bundle":"xyz.122990.tmuxweb"})[:200]); time.sleep(5)
    shot('/home/hatch/workspace/your_files/ui12-home.jpg')
