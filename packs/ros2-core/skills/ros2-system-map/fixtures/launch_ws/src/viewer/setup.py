from setuptools import setup

package_name = 'viewer'

setup(
    name=package_name,
    packages=[package_name],
    entry_points={'console_scripts': ['viewer = viewer.app:main']},
)
