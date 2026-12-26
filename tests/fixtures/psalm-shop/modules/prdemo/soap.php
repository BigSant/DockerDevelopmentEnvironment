<?php
// Psalm crashes on these ext-soap classes ("Could not get class storage for soapfault") unless psalm.xml enables soap.
class PrDemoSoap
{
    public function send(SoapClient $client)
    {
        try {
            return $client->__soapCall('send', []);
        } catch (SoapFault $fault) {
            return $this->describe($fault);
        }
    }

    private function describe(Throwable $exception)
    {
        return $exception instanceof SoapFault ? $exception->faultcode : get_class($exception);
    }
}
