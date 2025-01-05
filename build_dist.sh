# in docker container
python3 setup.py bdist_wheel
python3 setup.py sdist
cp dist/qsc_jimhe-1.0.0.tar.gz ~/.qsc
cp dist/QSC_jimhe-1.0.0-py3-none-any.whl ~/.qsc

# out of docker container
sudo cp data/QSC_jimhe-1.0.0-py3-none-any.whl dist/
sudo cp data/qsc_jimhe-1.0.0.tar.gz dist/
sudo swine upload dist/*