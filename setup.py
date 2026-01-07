from setuptools import setup
import glob

APP = ['main.py']
DATA_FILES = [
    ('assets', glob.glob('assets/*'))
]
OPTIONS = {
    'argv_emulation': True,
    'iconfile': 'icons/chorify.icns',
    'packages': ['PyQt6'],
    'frameworks': ['/opt/homebrew/opt/libffi/lib/libffi.8.dylib'],
    'plist': {
        'NSCameraUsageDescription': 'This app requires access to the camera to process video input.',
    }
}

setup(
    app=APP,
    name='Chorify',
    data_files=DATA_FILES,
    options={'py2app': OPTIONS},
    setup_requires=['py2app'],
)
