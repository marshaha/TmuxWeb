import sys, time
sys.path.insert(0,'/home/hatch/workspace/tmuxweb-ios-base/.scratch')
from cs import call, shot
print(call('carryseed_tap',{"text":"设置"})[:200]); time.sleep(3)
shot('/home/hatch/workspace/your_files/ui14-settings.jpg')
print(call('carryseed_tap',{"text":"关闭"})[:150]); time.sleep(2)
print(call('carryseed_kill',{"bundle":"xyz.122990.tmuxweb"})[:200]); time.sleep(2)
print(call('carryseed_open',{"bundle":"xyz.122990.tmuxweb"})[:150]); time.sleep(6)
shot('/home/hatch/workspace/your_files/ui14-restore.jpg')
