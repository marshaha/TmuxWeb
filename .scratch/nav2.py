import sys, time
sys.path.insert(0,'/home/hatch/workspace/tmuxweb-ios-base/.scratch')
from cs import call, shot
print(call('carryseed_open',{"bundle":"xyz.122990.tmuxweb"})[:150]); time.sleep(5)
shot('/home/hatch/workspace/your_files/ui14-sidebar.jpg')
print(call('carryseed_tap',{"text":"5037_DS"})[:200]); time.sleep(4)
shot('/home/hatch/workspace/your_files/ui14-chat.jpg')
print(call('carryseed_swipe',{"x":6,"y":700,"x1":420,"y1":700,"duration":0.5})[:200]); time.sleep(2)
shot('/home/hatch/workspace/your_files/ui14-slide.jpg')
