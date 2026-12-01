#WRITTEN BY: Ted Charles Brown
#ONLY FOR USE WITH PYPI

# IN THIS DIRECTORY (pixerapy/)
# python setup.py sdist bdist_wheel

# twine upload dist/* --verbose --repository-url https://upload.pypi.org/legacy/ --username __token__ --password %PYPI_API_TOKEN%


from setuptools import setup, find_packages

setup(
    name='PixeraPy',
    version='0.513.0',
    packages=find_packages(),
    package_data={'PixeraPy': ['pixera_api_index.json']},
    description='Python package for AVStumpfl, Pixera API',
    long_description=open('README.md').read(),
    long_description_content_type='text/markdown',
    url='https://github.com/Tedcharlesbrown/Pixera-TCB/tree/main/pixerapy',
    author='Ted Charles Brown',
    author_email='tedcharlesbrown@gmail.com',
    license='MIT',
    install_requires=[
        "requests"
    ],
    extras_require={
        # MCP server: pip install "PixeraPy[mcp]"  ->  pixerapy-mcp
        'mcp': ["mcp>=1.10", "websocket-client"],
    },
    entry_points={
        'console_scripts': ['pixerapy-mcp=PixeraPy.mcp_server:main'],
    },
    classifiers=[
        'Programming Language :: Python :: 3',
        'License :: OSI Approved :: MIT License',
        'Operating System :: OS Independent',
    ],
    python_requires='>=3.6',
)