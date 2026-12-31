#!/bin/bash

name="stremio-prowlarr-dev"

docker build -t $name .
docker rm -f $name
docker run -p 3001:3000 --net streaming_net --env NODE_ENV=development --name $name $name