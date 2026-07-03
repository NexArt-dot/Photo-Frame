from setuptools import setup
import PhotoFrame.versioneer as versioneer


setup(
      cmdclass=versioneer.get_cmdclass()
)
