import sys, time, json
sys.path.insert(0,'/home/hatch/workspace/tmuxweb-ios-base/.scratch')
from cs import call, shot
print(call('carryseed_open',{"bundle":"xyz.122990.tmuxweb"})[:200])
time.sleep(6)
shot('/home/hatch/workspace/your_files/ui14-launch.jpg')
# swipe right from left edge
print(call('carryseed_swipe',{"x1":8,"y1":700,"x2":420,"y2":700})[:300])
time.sleep(2)
shot('/home/hatch/workspace/your_files/ui14-sidebar.jpg')
