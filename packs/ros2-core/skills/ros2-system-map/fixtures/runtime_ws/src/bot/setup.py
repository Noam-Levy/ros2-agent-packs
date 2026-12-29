from glob import glob
from setuptools import setup
setup(name='bot', version='0.0.1', packages=['bot'], data_files=[('share/ament_index/resource_index/packages', ['resource/bot']), ('share/bot', ['package.xml']), ('share/bot/launch', glob('launch/*')), ('share/bot/config', glob('config/*'))],
      entry_points={'console_scripts': ['drive = bot.drive:main', 'plan = bot.plan:main']})
