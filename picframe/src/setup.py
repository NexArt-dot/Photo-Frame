from setuptools import setup
import picframe.versioneer as versioneer


setup(
      cmdclass=versioneer.get_cmdclass()
)
